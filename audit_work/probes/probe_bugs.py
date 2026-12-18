"""Executed probes confirming suspected bugs. Read-only vs live DB (uses a copy)."""
import io, itertools, os, sqlite3, sys, contextlib
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.chdir(Path(__file__).resolve().parent)  # keep any stray writes inside probes/
import numpy as np

RESULTS = []
def report(name, ok, detail):
    RESULTS.append((name, ok, detail))
    print(f"[{'CONFIRMED' if ok else 'not-repro'}] {name}: {detail}")

# ============ 1. WHEELS data + exhaustive guarantee verification ============
# C1 fix (audit 2026-12-15): claims are now read from the verified
# WHEEL_GUARANTEES metadata instead of the old hardcoded (false) claims,
# so this probe checks whatever the app currently advertises.
from lotto_wheels import WHEELS, WHEEL_GUARANTEES
for name, (tickets, pb) in WHEELS.items():
    bad = [t for t in tickets if len(t) != 6 or len(set(t)) != 6 or not all(1 <= n <= 40 for n in t)]
    dups = len(tickets) - len(set(tickets))
    report(f"WHEELS[{name}] ticket validity", not bad and not dups,
           f"{len(tickets)} tickets, invalid={bad[:2]}, duplicate_tickets={dups}")

def check_cover(tickets, pool, trigger, win, min_tickets=1):
    ts = [set(t) for t in tickets]
    uncovered = []
    for combo in itertools.combinations(pool, trigger):
        cs = set(combo)
        n = sum(1 for t in ts if len(t & cs) >= win)
        if n < min_tickets:
            uncovered.append((combo, n))
    return uncovered

pools = {n: sorted({x for t in WHEELS[n][0] for x in t}) for n in WHEELS}
for nm, (trig, win, mt, _desc) in WHEEL_GUARANTEES.items():
    u = check_cover(WHEELS[nm][0], pools[nm], trig, win, mt)
    report(f"{nm} {win}-if-{trig} (min {mt}) guarantee", not u, f"uncovered={u[:3]}")

from bluskov_wheel_library import DOUBLE_4IF4_10, substitute_numbers
u = check_cover(DOUBLE_4IF4_10, list(range(1, 11)), 4, 4, 2)
report("Bluskov #88 TWO 4-if-4", not u, f"uncovered={u[:3]}")
nf = Counter(n for t in DOUBLE_4IF4_10 for n in t)
pf = Counter(tuple(sorted(p)) for t in DOUBLE_4IF4_10 for p in itertools.combinations(t, 2))
report("Bluskov #88 balance (18/10)", set(nf.values()) == {18} and set(pf.values()) == {10},
       f"number_freq set={set(nf.values())}, pair_freq set={set(pf.values())}")
# B1 (M11): invalid user numbers now raise ValueError — explicit rejection
# is the fixed behavior (not-repro).
try:
    t = substitute_numbers(DOUBLE_4IF4_10, [3, 7, 12, 14, 18, 22, 29, 33, 40, 46])
    report("substitute_numbers accepts 46 (>40)", any(46 in x for x in t), f"first ticket={t[0]}")
except ValueError as e:
    report("substitute_numbers accepts 46 (>40)", False, f"rejected: {e}")
try:
    t = substitute_numbers(DOUBLE_4IF4_10, [5]*10)
    report("substitute_numbers accepts duplicates", any(len(set(x)) < 6 for x in t), f"first ticket={t[0]}")
except ValueError as e:
    report("substitute_numbers accepts duplicates", False, f"rejected: {e}")

# ============ 2. wheel_generator logic bugs ============
from wheel_generator import generate_abbreviated_wheel
# B1 (M4): out-of-range pools now raise ValueError at entry.
try:
    tk, desc = generate_abbreviated_wheel([0, 41, 42, 43, 44, 45, 46], "4 if 4")
    report("wheel_generator accepts out-of-range pool", bool(tk) and any(n < 1 or n > 40 for t in tk for n in t),
           f"first ticket={tk[0] if tk else None}")
except ValueError as e:
    report("wheel_generator accepts out-of-range pool", False, f"rejected at entry: {e}")
pool = list(range(1, 11))
tk, desc = generate_abbreviated_wheel(pool, "4 if 4", sum_range=(30, 36))
ts = [set(t) for t in tk]
unc = [c for c in itertools.combinations(pool, 4) if not any(set(c) <= s for s in ts)]
report("sum_range breaks guarantee silently", bool(unc) and "covered" not in desc.lower(),
       f"uncovered={len(unc)} combos, desc={desc!r}")
found = None
for sr in [None, (30, 40), (35, 45), (40, 50), (45, 60), (30, 36)]:
    for mt in [5, 10, 20, 50]:
        tk, desc = generate_abbreviated_wheel(pool, "4 if 4", max_bonus_coverage=True, sum_range=sr, max_tickets=mt)
        ts = [set(t) for t in tk]
        unc = [c for c in itertools.combinations(pool, 4) if not any(set(c) <= s for s in ts)]
        if unc and "covered" not in desc.lower():
            found = (sr, mt, len(unc), desc); break
    if found: break
report("max_bonus_coverage early-stop breaks guarantee silently", found is not None, str(found))
tk, desc = generate_abbreviated_wheel(list(range(1, 21)), "4 if 4", prefer_numbers=[35, 36, 37, 38, 39, 40])
pool_used = sorted({n for t in tk for n in t})
report("prefer_numbers trim keeps smallest (not low-freq)", 35 in pool_used and 1 in pool_used and 20 not in pool_used,
       f"pool_used={pool_used}")
tk, desc = generate_abbreviated_wheel(list(range(1, 23)), "4 if 4", max_tickets=30)
report("heuristic wheel still claims guarantee", "guaranteed" in desc.lower(), f"desc={desc!r}")

# ============ 3. lotto_wheels analysis edge cases ============
from lotto_wheels import sum_range, numerical_attraction, lucky_dip, check_wheel
import lotto_wheels
def mkdraw(nums, pb=5, bonus=7, date="2026-01-03"):
    return (nums, pb, bonus, date)
short = [mkdraw([1, 2, 3, 4, 5, 6]) for _ in range(6)]
try:
    sum_range(short); report("sum_range crashes on 6 draws", False, "no crash")
except ValueError as e:
    report("sum_range crashes on 6 draws", True, f"ValueError: {e}")
try:
    sum_range([]); report("sum_range crashes on empty", False, "no crash")
except ValueError as e:
    report("sum_range crashes on empty", True, f"ValueError: {e}")
na = numerical_attraction([mkdraw([1, 3, 5, 7, 9, 11]) for _ in range(5)])
report("numerical_attraction wrong denominator", abs(na - 5/30) < 1e-9, f"5/5 adjacent draws -> {na} (should be 1.0)")
import random as _r
_r.seed(3)
old = [mkdraw(_r.sample(range(1, 41), 6), pb=0, date=f"2000-01-{i+1:02d}") for i in range(30)]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    lucky_dip(old)
out = buf.getvalue()
report("lucky_dip emits Powerball 0", "PB 0" in out, next((l for l in out.splitlines() if "Numbers" in l), out[:80]))
_r.seed(1)
conc = [mkdraw([1] + _r.sample(range(2, 41), 5)) for _ in range(30)]
try:
    with contextlib.redirect_stdout(io.StringIO()):
        lucky_dip(conc)
    report("lucky_dip crashes when pos_pool<4", False, "no crash")
except ValueError as e:
    report("lucky_dip crashes when pos_pool<4", True, f"ValueError: {e}")
# check_wheel: 6 matches, PB miss -> counted as NO WIN
import prize_calculator, database_engine, database
prize_calculator.fetch_payouts = lambda *a, **k: None
# C2 fix (audit 2026-12-15): the stub keeps prizes at $0 (offline) but must
# return the official division fields, because check_wheel now scores via
# resolve_divisions. The verdict below therefore checks DIVISION COUNTING
# (is the 6-match counted as Div 1?), not the stubbed dollar total.
def _stub_prize(m, b, p, draw_date=None):
    ld, pd = prize_calculator.resolve_divisions(m, b, p, draw_date=draw_date)
    return {"total_prize": 0.0, "is_estimated": True, "main_division": ld, "pb_division": pd}
prize_calculator.get_prize_for_matches = _stub_prize
eng_copy = database_engine.create_engine(f"sqlite:///{Path('probe_copy.db').resolve()}")
database_engine.get_engine = lambda: eng_copy
database.get_engine = lambda: eng_copy
lotto_wheels.get_engine = lambda: eng_copy
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    check_wheel("jackpot7", "9,11,12,14,38,39", 5)  # exact ticket match, wheel_pb=3 != 5
out = buf.getvalue()
tp = next((l for l in out.splitlines() if "Total prize" in l), "")
div_lines = [l.strip() for l in out.splitlines() if l.strip().startswith("Div ")]
report("check_wheel: 6-match+PB-miss scored as loss", "Div 1" not in out,
       f"{tp.strip()} | divisions={div_lines} | official resolve_divisions(6,False,False)={prize_calculator.resolve_divisions(6, False, False)}")

# ============ 4. predictions edge cases ============
from predictions import frequency, markov, ensemble
try:
    frequency([]); report("frequency([]) crashes", False, "no crash")
except IndexError as e:
    report("frequency([]) crashes", True, f"IndexError: {e}")
try:
    ensemble([]); report("ensemble([]) crashes", False, "no crash")
except IndexError as e:
    report("ensemble([]) crashes", True, f"IndexError: {e}")
d0 = [mkdraw([1,2,3,4,5,6], pb=0), mkdraw([7,8,9,10,11,12], pb=0), mkdraw([13,14,15,16,17,18], pb=0)]
r = markov(d0)
# B2 (M8): the bug signature is PB=14 derived purely from pb=0 rows via
# pb_trans[-1][-1]. The old assertion (1 <= PB <= 14) could not distinguish
# fixed behavior; post-fix, pb=0 rows are excluded from PB modeling and an
# all-zero history yields powerball=None (typed "no PB information").
report("markov silently accepts pb=0 (index -1 wrap)", r["powerball"] == 14,
       f"all-pb=0 history returned PB={r['powerball']} (pre-fix: 14 via row -1 alias; post-fix: None, zero rows excluded)")
old30 = [mkdraw([1,2,3,4,5,6], pb=0) for _ in range(30)]
try:
    ensemble(old30); report("ensemble KeyError on pb=0", False, "no crash")
except KeyError as e:
    report("ensemble KeyError on pb=0", True, f"KeyError: {e}")

# ============ 5. generate_ticket fallback violates constraints ============
import steps.generate_ticket as gt
from pipeline import DataPipeline
gt.MAX_RESAMPLE_TRIES = 0  # force the fallback path
overlap_viol = []; pb_viol = []
for seed in range(20):
    np.random.seed(seed)
    p = DataPipeline()
    n = gt.NUM_MAIN_NUMBERS + gt.NUM_POWERBALLS
    p.add_data("deep_learning_predictions", np.ones(n) / n)
    ticket = gt.generate_ticket(p)
    for i in range(len(ticket)):
        for j in range(i):
            ov = len(set(ticket[i]["line"]) & set(ticket[j]["line"]))
            if ov > gt.MAX_OVERLAP_MAIN: overlap_viol.append((seed, i, j, ov))
    pbc = Counter(t["powerball"] for t in ticket)
    if any(v > gt.MAX_SAME_POWERBALL for v in pbc.values()): pb_viol.append((seed, dict(pbc)))
report("generate_ticket fallback breaks overlap cap", bool(overlap_viol), f"{len(overlap_viol)} violations in 20 seeds, e.g. {overlap_viol[:3]}")
report("generate_ticket fallback breaks PB cap", bool(pb_viol), f"e.g. {pb_viol[:2]}")
gt.MAX_RESAMPLE_TRIES = 300
p2 = DataPipeline()
p2.add_data("deep_learning_predictions", np.ones(50) / 50)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    gt.generate_ticket(p2)
report("50-wide model output discarded in post era", "uniform fallback" in buf.getvalue(),
       f"expected_len={gt.NUM_MAIN_NUMBERS + gt.NUM_POWERBALLS}; msg={buf.getvalue().strip()!r}")

# ============ 6. C3: EV simulation draw legality + era-correct PB range ============
# Post-fix: measure the public sampler directly. Pre-fix: capture
# simulate_bonus_ev's internal sampling with a recording RNG wrapper.
try:
    from backtest import simulate_draws
    d = simulate_draws(20_000, seed=123)
    coll = sum(int(b) in set(m) for b, m in zip(d["bonus"], d["mains"]))
    pb_obs_max = int(d["powerball"].max())
    report("EV sim illegal bonus / era-wrong PB range",
           coll > 0 or d["pb_max"] != 14 or pb_obs_max <= 10,
           f"bonus-in-mains={coll}/20000, pb_max={d['pb_max']}, observed PB max={pb_obs_max}")
except ImportError:
    from unittest.mock import patch as _patch
    import backtest as _bt
    class _RecRng:
        def __init__(self, real):
            self._r = real; self.mains = []; self.bonus = None; self.pb_high = None
        def choice(self, *a, **k):
            out = self._r.choice(*a, **k)
            if a and a[0] == 40 and k.get("size") == 6:
                self.mains.append(np.asarray(out) + 1)
            return out
        def integers(self, low, high=None, **k):
            out = self._r.integers(low, high, **k)
            if low == 1 and high == 41: self.bonus = np.asarray(out)
            if low == 1 and high in (11, 15): self.pb_high = high
            return out
        def __getattr__(self, name): return getattr(self._r, name)
    _rec = _RecRng(np.random.default_rng(123))
    with _patch.object(_bt.np.random, "default_rng", lambda *a, **k: _rec):
        _bt.simulate_bonus_ev("single1", num_sims=20_000)
    _coll = sum(int(b) in set(m) for b, m in zip(_rec.bonus, _rec.mains))
    report("EV sim illegal bonus / era-wrong PB range",
           _coll > 0 or _rec.pb_high != 15,
           f"bonus-in-mains={_coll}/20000={_coll/20000:.4f}, PB sampler high={_rec.pb_high} (exclusive; 11 means 1-10)")

print("\n==== SUMMARY ====")
print(f"{sum(1 for _,ok,_ in RESULTS if ok)}/{len(RESULTS)} probes confirmed")
