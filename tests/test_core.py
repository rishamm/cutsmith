import numpy as np

from cutsmith.looks import apply_look, resolve_look
from cutsmith.plan import EditPlan, Look
from cutsmith.planner import RulePlanner
from cutsmith.render import _atempo_chain, _fit_text, _subtract

ANALYSIS = {"duration": 120.0, "width": 1920, "height": 1080, "has_audio": True, "color": {}}


def test_subtract_removes_inner_and_edge_cuts():
    assert _subtract([(0, 10)], [(2, 3), (9, 12)]) == [(0, 2), (3, 9)]
    assert _subtract([(0, 5)], [(-1, 6)]) == []


def test_neutral_look_is_identity():
    rgb = np.random.default_rng(0).random((500, 3))
    out = apply_look(rgb, resolve_look(Look()))
    assert np.abs(out - rgb).max() < 1e-6


def test_noir_is_monochrome_and_intensity_blends():
    rgb = np.array([[0.8, 0.2, 0.1]])
    noir = apply_look(rgb, resolve_look(Look(base_look="noir")))
    assert np.ptp(noir) < 1e-6
    half = apply_look(rgb, resolve_look(Look(base_look="noir", intensity=0.5)))
    assert np.allclose(half, (rgb + noir) / 2)


def test_plan_values_layer_on_base_look():
    look = resolve_look(Look(base_look="warm_film", temperature=0.2, saturation=1.2))
    assert abs(look.temperature - 0.5) < 1e-9          # additive
    assert abs(look.saturation - 0.95 * 1.2) < 1e-9     # multiplicative


def test_rule_planner_social_brief():
    plan = RulePlanner().plan("TikTok with no pauses, vintage vibe, title 'Hello'", ANALYSIS)[0]
    assert plan.reframe.aspect == "9:16" and plan.max_duration == 60
    assert plan.silence_removal.enabled and plan.look.base_look == "vintage_fade"
    assert plan.text_overlays[0].text == "Hello"


def test_rule_planner_variants_differ():
    plans = RulePlanner().plan("cinematic", ANALYSIS, variants=3)
    assert len({p.look.base_look for p in plans}) == 3


def test_text_fits_vertical_frame():
    text, px = _fit_text("Day 1 of building in public", 606, 1080, 0.08)
    assert max(len(l) for l in text.split("\n")) * 0.62 * px <= 606 * 0.9 + 1


def test_atempo_chain_handles_extremes():
    assert _atempo_chain(1.0) == []
    assert _atempo_chain(3.0) == ["atempo=2.0", "atempo=1.5000"]


def test_plan_json_roundtrip():
    plan = EditPlan(title="t", rationale="r", look=Look(base_look="noir"))
    assert EditPlan.model_validate_json(plan.model_dump_json()) == plan


def test_highlight_rolloff_is_monotonic_and_bounded():
    ramp = np.linspace(0, 1, 256)[:, None].repeat(3, axis=1)
    out = apply_look(ramp, resolve_look(Look(exposure=1.0, contrast=1.3)))
    assert np.all(np.diff(out[:, 0]) >= -1e-9) and out.max() <= 1.0


# ---- color script
from cutsmith.plan import ColorBeat
from cutsmith.planner import _rule_color_script
from cutsmith.render import color_beats_out, source_to_output


def test_source_to_output_skips_cut_material():
    ranges = [(0, 2), (3, 6)]
    assert source_to_output(1.0, ranges, 1.0) == 1.0
    assert source_to_output(2.5, ranges, 1.0) == 2.0      # inside a cut: snaps forward
    assert source_to_output(4.0, ranges, 2.0) == 1.5      # speed halves output time


def test_color_beats_map_to_output_and_center_blend():
    plan = EditPlan(title="t", rationale="r", color_script=[
        ColorBeat(start=0, mood="cold", look=Look(base_look="cool_cinematic")),
        ColorBeat(start=5, mood="warm", look=Look(base_look="golden_hour"), transition_sec=2),
        ColorBeat(start=50, mood="never", look=Look()),    # after the end: dropped
    ])
    beats = color_beats_out(plan, [(0, 2), (3, 8)], 1.0, 7.0)
    assert [(s, d, b.mood) for s, d, b in beats] == [(0.0, 0.0, "cold"), (3.0, 2.0, "warm")]


def test_rule_planner_reads_emotional_arc():
    a = {"duration": 12, "scenes": [6.0]}
    arc = _rule_color_script("go from cold to warm", a)
    assert [(b.start, b.look.base_look) for b in arc] == [(0.0, "cool_cinematic"), (6.0, "golden_hour")]
    assert len(_rule_color_script("tell it as a story", a)) == 3
    assert _rule_color_script("make it vibrant", a) == []


def test_story_brief_is_not_mistaken_for_vertical():
    plan = RulePlanner().plan("tell it as a story", ANALYSIS)[0]
    assert plan.reframe.aspect == "original" and plan.color_script


def test_rules_title_phrasings_and_revision():
    from cutsmith.planner import RulePlanner
    from cutsmith.plan import EditPlan, Look, Reframe
    a = {"duration": 12.0, "has_audio": True, "color": {}}
    r = RulePlanner()
    for q in ['ADD TITLE AT THE START "WINTER"', 'title "WINTER"', "title 'WINTER'", "add a caption “WINTER”"]:
        assert [t.text for t in r.plan(q, a)[0].text_overlays] == ["WINTER"], q
    end = r.plan('put the text "THE END" at the end', a)[0].text_overlays[0]
    assert end.start > 6
    cur = EditPlan(title="Moody", rationale="", reframe=Reframe(aspect="9:16"), look=Look(base_look="noir", grain=0.3))
    rev = r.plan('ADD TITLE AT THE START "WINTER"', a, current=cur)[0]
    assert rev.reframe.aspect == "9:16" and rev.look.base_look == "noir" and rev.look.grain == 0.3
    assert [t.text for t in rev.text_overlays] == ["WINTER"]


def test_pause_removal_never_removes_everything(tmp_path):
    """Footage with no speech (quiet ambience) reads as one long pause; keep it instead of failing."""
    import subprocess
    from cutsmith.analyze import analyze, probe
    from cutsmith.plan import EditPlan, SilenceRemoval
    from cutsmith.render import render
    src = tmp_path / "quiet.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=15:duration=4",
                    "-f", "lavfi", "-i", "sine=frequency=200:duration=4,volume=-50dB", "-shortest",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(src)], check=True)
    plan = EditPlan(title="t", rationale="", silence_removal=SilenceRemoval(enabled=True))
    out = tmp_path / "out.mp4"
    summary = render(plan, src, out, analyze(src), preview=True)
    assert probe(out)["duration"] > 3.5
    assert any("pause removal skipped" in n for n in summary["notes"])
