"""Example: your own planner as a Python class.

    cutsmith edit in.mp4 "brand intro" --planner examples/my_planner.py:BrandPlanner

Put any model call inside plan(): a fine-tuned model, a local LLM, your own agent
framework, or plain rules. Return EditPlan objects; Cutsmith validates and renders them.
"""
from cutsmith.plan import EditPlan, Look, TextOverlay, Transitions
from cutsmith.planner import RulePlanner


class BrandPlanner:
    name = "brand-planner"

    def __init__(self):
        self.fallback = RulePlanner()         # reuse the built-in keyword understanding
        self.last_usage = {"cost_usd": 0.0}  # optional: report tokens/cost for the logs

    def plan(self, prompt, analysis, variants=1, presets=None):
        plans = self.fallback.plan(prompt, analysis, variants, presets)
        for p in plans:
            # House style: always our signature grade, a gentle fade and a brand sting.
            p.look = Look(base_look="teal_orange", intensity=0.8, grain=0.15, vignette=0.2)
            p.transitions = Transitions(fade_in=0.4, fade_out=0.6)
            p.text_overlays.append(TextOverlay(text="cutsmith.studio", start=0.5, end=2.5,
                                               position="bottom", size=0.04))
            p.title = f"Brand: {p.title}"
        return plans
