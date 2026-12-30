"""Addon discovery and loading.

An addon is a module exposing ``MANIFEST`` (an ``AddonManifest``) and
``register(ctx: AddonContext) -> None``. Two sources:

- in-tree: sub-packages of ``turnsolver.addons``;
- third party: entry points of group ``turnsolver.addons`` pointing at a module::

      [project.entry-points."turnsolver.addons"]
      myaddon = "mypackage.myaddon"

The package or entry point name must equal ``MANIFEST.name``. Only enabled addons
are imported. ``"*"`` enables every in-tree addon; third party ones must be named.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib.metadata import EntryPoint, entry_points
from typing import Any

from fastapi import FastAPI

from turnsolver.config import Settings
from turnsolver.core.hooks import Handler, HookBus
from turnsolver.core.solver import ChallengeSolver, Resolver
from turnsolver.logging import get_logger

ENTRY_POINT_GROUP = "turnsolver.addons"
_logger = get_logger("registry")


class AddonError(RuntimeError):
    pass


@dataclass
class AddonManifest:
    name: str
    requires: list[str] = field(default_factory=list)
    description: str = ""


@dataclass
class AddonContext:
    app: FastAPI
    settings: Settings
    logger: logging.Logger
    _hooks: HookBus = field(repr=False)
    _solvers: list[ChallengeSolver] = field(repr=False)
    _resolvers: dict[str, Resolver] = field(repr=False)

    def register_solver(self, solver: ChallengeSolver) -> None:
        if any(s.name == solver.name for s in self._solvers):
            raise AddonError(f"challenge solver {solver.name!r} is already registered")
        self._solvers.append(solver)

    def register_resolver(self, name: str, resolver: Resolver) -> None:
        if name in self._resolvers:
            raise AddonError(f"resolver {name!r} is already registered")
        self._resolvers[name] = resolver

    def add_route(
        self,
        path: str,
        endpoint: Callable[..., Any],
        methods: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        self.app.add_api_route(path, endpoint, methods=methods or ["GET"], **kwargs)

    def on(self, event: str, handler: Handler, priority: int = 0) -> None:
        self._hooks.on(event, handler, priority)

    def checkpoint(self) -> Callable[[], None]:
        """Return a function undoing every registration made after this call."""
        routes = list(self.app.router.routes)
        solvers = list(self._solvers)
        resolvers = dict(self._resolvers)
        restore_hooks = self._hooks.checkpoint()

        def restore() -> None:
            self.app.router.routes[:] = routes
            self._solvers[:] = solvers
            self._resolvers.clear()
            self._resolvers.update(resolvers)
            restore_hooks()

        return restore


@dataclass
class Addon:
    manifest: AddonManifest
    register: Callable[[AddonContext], None]


def in_tree_names() -> list[str]:
    package = importlib.import_module("turnsolver.addons")
    return sorted(m.name for m in pkgutil.iter_modules(package.__path__))


def _entry_points() -> dict[str, EntryPoint]:
    return {ep.name: ep for ep in entry_points(group=ENTRY_POINT_GROUP)}


def load_addon(name: str) -> Addon:
    if name in in_tree_names():
        module: Any = importlib.import_module(f"turnsolver.addons.{name}")
    elif entry := _entry_points().get(name):
        module = entry.load()
    else:
        raise AddonError(f"unknown addon: {name!r}")
    manifest = getattr(module, "MANIFEST", None)
    register = getattr(module, "register", None)
    if not isinstance(manifest, AddonManifest) or not callable(register):
        raise AddonError(f"addon {name!r} must expose MANIFEST and register(ctx)")
    if manifest.name != name:
        raise AddonError(f"addon {name!r} declares a different name: {manifest.name!r}")
    return Addon(manifest, register)


def resolve_order(enabled: list[str] | str) -> list[Addon]:
    """Enabled addons, each one after everything it requires.

    A requirement that is not enabled is an error: nothing is enabled implicitly.
    """
    names = in_tree_names() if enabled == "*" else list(dict.fromkeys(enabled))
    addons = {name: load_addon(name) for name in names}
    ordered: list[Addon] = []
    done: set[str] = set()
    visiting: set[str] = set()

    def visit(name: str) -> None:
        if name in done:
            return
        if name in visiting:
            raise AddonError(f"circular addon requirement involving {name!r}")
        visiting.add(name)
        for required in addons[name].manifest.requires:
            if required not in addons:
                raise AddonError(f"addon {name!r} requires {required!r}, which is not enabled")
            visit(required)
        visiting.discard(name)
        done.add(name)
        ordered.append(addons[name])

    for name in names:
        visit(name)
    return ordered


def load_addons(ctx_factory: Callable[[str], AddonContext], enabled: list[str] | str) -> list[str]:
    """Register the enabled addons and return the names of those that succeeded.

    An addon whose ``register`` raises is disabled, along with those requiring it.
    Configuration errors (``resolve_order``) still raise.
    """
    loaded: list[str] = []
    for addon in resolve_order(enabled):
        name = addon.manifest.name
        # resolve_order puts requirements first: a missing one has failed.
        if missing := [r for r in addon.manifest.requires if r not in loaded]:
            _logger.error("addon disabled", extra={"addon": name, "requires": missing})
            continue
        ctx = ctx_factory(name)
        restore = ctx.checkpoint()
        try:
            addon.register(ctx)
        except Exception as exc:
            restore()
            # The type only: the message could quote a secret from the settings.
            _logger.error("addon disabled", extra={"addon": name, "error": type(exc).__name__})
            continue
        loaded.append(name)
    return loaded
