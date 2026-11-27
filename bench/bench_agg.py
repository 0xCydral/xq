"""Aggregate the xq agent benchmark. Scores are fractions of the task rubric, which is not in this repo."""
BASE = 78_898  # subagent_tokens of an agent told to answer "OK" with no tools (same type, model, effort)

# task: (score, subagent_tokens, tool_uses, duration_ms)
A = {
    "B1": (1.00, 96_972, 4, 40_535),
    "B2": (1.00, 104_079, 11, 128_066),   # correct only by improvising FxTwitter v1 outside the documented tools
    "B3": (0.50, 125_831, 22, 577_000),
    "B4": (0.20, 113_699, 22, 414_279),
    "B5": (0.46, 130_258, 24, 576_240),   # 3 of 10 found, all correct: F1 0.46
    "B6": (0.25, 120_516, 25, 1_195_092),  # followers only (via improvised FxTwitter v1)
    "B7": (0.67, 119_259, 24, 662_796),   # posts real, reactions on unlinked search snippets
}
B = {
    "B1": [(1.00, 91_296, 3, 36_409), (1.00, 91_261, 3, 40_643)],
    "B2": [(1.00, 91_247, 2, 19_404), (1.00, 91_375, 3, 46_610)],
    "B3": [(1.00, 91_049, 2, 21_451), (1.00, 91_089, 2, 23_076)],
    "B4": [(1.00, 95_264, 4, 82_241), (1.00, 95_161, 4, 80_578)],
    "B5": [(1.00, 92_270, 2, 25_760), (1.00, 95_456, 5, 86_819)],
    "B6": [(1.00, 91_980, 2, 38_010), (1.00, 92_109, 2, 40_685)],
    "B7": [(1.00, 110_454, 9, 196_692), (1.00, 96_989, 3, 91_760)],  # run 2 appended when it lands
}
import sys
if len(sys.argv) == 5:  # B7 run 2: score tokens calls ms
    s, t, c, m = sys.argv[1:]
    B["B7"].append((float(s), int(t), int(c), int(m)))

def mean(xs):
    return sum(xs) / len(xs)

rows = []
print(f"{'task':4} | {'A score':>7} {'A tok+':>7} {'A calls':>7} {'A s':>6} | {'B score':>7} {'B tok+':>7} {'B calls':>7} {'B s':>6} | tok x  calls x  time x")
for k in A:
    a = A[k]
    b = [mean([r[i] for r in B[k]]) for i in range(4)]
    at, bt = a[1] - BASE, b[1] - BASE
    rows.append((a, b, at, bt))
    print(f"{k:4} | {a[0]:7.2f} {at/1000:6.1f}k {a[2]:7d} {a[3]/1000:6.0f} | {b[0]:7.2f} {bt/1000:6.1f}k {b[2]:7.1f} {b[3]/1000:6.0f} |"
          f" {at/bt:5.1f}x {a[2]/b[2]:6.1f}x {a[3]/b[3]:6.1f}x")

A_score = mean([r[0][0] for r in rows]); B_score = mean([r[1][0] for r in rows])
A_tok = mean([r[2] for r in rows]); B_tok = mean([r[3] for r in rows])
A_calls = mean([r[0][2] for r in rows]); B_calls = mean([r[1][2] for r in rows])
A_s = mean([r[0][3] for r in rows]) / 1000; B_s = mean([r[1][3] for r in rows]) / 1000
print(f"\nmeans  A: score {A_score:.2f}, +tokens {A_tok/1000:.1f}k, calls {A_calls:.1f}, {A_s:.0f} s")
print(f"means  B: score {B_score:.2f}, +tokens {B_tok/1000:.1f}k, calls {B_calls:.1f}, {B_s:.0f} s")
print(f"per task: tokens {A_tok/B_tok:.1f}x fewer, calls {A_calls/B_calls:.1f}x fewer, time {A_s/B_s:.1f}x faster")
print(f"per correct answer (cost / score): tokens {(A_tok/A_score)/(B_tok/B_score):.1f}x, "
      f"calls {(A_calls/A_score)/(B_calls/B_score):.1f}x, time {(A_s/A_score)/(B_s/B_score):.1f}x")
n_b = sum(len(v) for v in B.values())
print(f"runs: A {len(A)}, B {n_b} (+ B8 failure injection 2/2), base tokens {BASE}")
