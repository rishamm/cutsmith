#!/usr/bin/env node
// Example: a planner in any language, using the cmd: protocol.
//   cutsmith edit in.mp4 "make a teaser" --planner "cmd:node examples/agent.js"
// Reads the request JSON on stdin, writes {"plans": [...]} on stdout.
// Call your own LLM or agent framework here instead of these rules.
let input = "";
process.stdin.on("data", (c) => (input += c));
process.stdin.on("end", () => {
  const req = JSON.parse(input);
  const dur = req.analysis.duration || 0;
  const teaser = Math.min(15, dur);
  const plans = [];
  for (let i = 0; i < req.variants; i++) {
    plans.push({
      title: `JS teaser ${i + 1}`,
      rationale: "Fast teaser: first 15 seconds, sped up, punchy grade.",
      keep_segments: [{ start: 0, end: teaser }],
      speed: 1.2,
      look: { base_look: ["vibrant_pop", "cool_cinematic", "golden_hour"][i % 3], contrast: 1.1 },
      transitions: { fade_in: 0.3, fade_out: 0.5 },
      text_overlays: /teaser|trailer/i.test(req.prompt)
        ? [{ text: "Coming soon", start: 0.3, end: 2.5, position: "center", size: 0.08 }] : [],
    });
  }
  process.stdout.write(JSON.stringify({ plans }));
});
