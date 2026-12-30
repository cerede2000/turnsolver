import sys
from types import SimpleNamespace

import pytest

from turnsolver.app import build_app
from turnsolver.config import Settings
from turnsolver.core import registry
from turnsolver.core.registry import AddonError, AddonManifest, resolve_order
from turnsolver.core.solver import ChallengeSolver


def names(enabled):
    return [addon.manifest.name for addon in resolve_order(enabled)]


def test_all_stubs_load_and_respect_requires():
    app = build_app(Settings())
    assert sorted(app.state.addons) == ["dlprotect", "loadix", "turnstile"]
    assert app.state.addons.index("turnstile") < app.state.addons.index("loadix")
    assert [s.name for s in app.state.solvers] == ["basic_clearance", "turnstile"]
    assert app.state.solvers[1].priority == 100
    assert all(isinstance(s, ChallengeSolver) for s in app.state.solvers)


def test_requirement_is_ordered_first_whatever_the_listing():
    assert names(["loadix", "turnstile"]) == ["turnstile", "loadix"]


def test_disabled_addon_is_not_loaded(monkeypatch):
    monkeypatch.delitem(sys.modules, "turnsolver.addons.dlprotect", raising=False)
    app = build_app(Settings(addons_enabled=["turnstile"]))
    assert app.state.addons == ["turnstile"]
    assert "turnsolver.addons.dlprotect" not in sys.modules


def test_missing_requirement_and_unknown_addon():
    with pytest.raises(AddonError, match="requires 'turnstile'"):
        names(["loadix"])
    with pytest.raises(AddonError, match="unknown addon"):
        names(["nope"])


def test_entry_point_addon(monkeypatch):
    calls = []
    module = SimpleNamespace(
        MANIFEST=AddonManifest(name="extra", requires=["turnstile"]),
        register=lambda ctx: calls.append(ctx.settings),
    )
    entry = SimpleNamespace(load=lambda: module)
    monkeypatch.setattr(registry, "_entry_points", lambda: {"extra": entry})

    assert "extra" not in names("*")
    app = build_app(Settings(addons_enabled=["extra", "turnstile"]))
    assert app.state.addons == ["turnstile", "extra"]
    assert len(calls) == 1


def test_addon_failing_to_register_is_disabled(monkeypatch, caplog):
    def failing(ctx):
        ctx.register_solver(SimpleNamespace(name="half"))
        ctx.register_resolver("half", SimpleNamespace(name="half"))
        ctx.add_route("/half", lambda: None)
        ctx.on("on_response", lambda **kwargs: None)
        raise RuntimeError("s3cret-in-message")

    def entry(name, register, requires=()):
        module = SimpleNamespace(
            MANIFEST=AddonManifest(name=name, requires=list(requires)), register=register
        )
        return SimpleNamespace(load=lambda: module)

    called = []
    monkeypatch.setattr(
        registry,
        "_entry_points",
        lambda: {
            "broken": entry("broken", failing),
            "child": entry("child", called.append, ["broken"]),
            "grandchild": entry("grandchild", called.append, ["child"]),
        },
    )
    with caplog.at_level("ERROR"):
        app = build_app(
            Settings(addons_enabled=["grandchild", "child", "broken", "turnstile", "dlprotect"])
        )
    assert app.state.addons == ["turnstile", "dlprotect"]
    assert called == []
    assert [s.name for s in app.state.solvers] == ["basic_clearance", "turnstile"]
    assert list(app.state.resolvers) == ["dlprotect"]
    assert app.state.hooks.handlers("on_response") == []
    paths = {getattr(route, "path", None) for route in app.router.routes}
    assert "/half" not in paths
    disabled = {r.addon: r for r in caplog.records if r.msg == "addon disabled"}
    assert set(disabled) == {"broken", "child", "grandchild"}
    assert disabled["broken"].error == "RuntimeError"
    assert "s3cret" not in caplog.text


def test_circular_requirement(monkeypatch):
    def entry(name, other):
        module = SimpleNamespace(
            MANIFEST=AddonManifest(name=name, requires=[other]), register=lambda ctx: None
        )
        return SimpleNamespace(load=lambda: module)

    monkeypatch.setattr(
        registry, "_entry_points", lambda: {"a": entry("a", "b"), "b": entry("b", "a")}
    )
    with pytest.raises(AddonError, match="circular"):
        names(["a", "b"])


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("*", "*"),
        ("turnstile,loadix", ["turnstile", "loadix"]),
        ('["turnstile"]', ["turnstile"]),
        ("", []),
    ],
)
def test_addons_enabled_from_env(monkeypatch, raw, expected):
    monkeypatch.setenv("TURNSOLVER_ADDONS_ENABLED", raw)
    assert Settings().addons_enabled == expected
