import itertools
import random
import time
from collections import Counter
from pathlib import Path

import streamlit as st

from powerball_rules import LOTTO_NUMBERS_PER_DRAW, POWERBALL_MAX_NEW

import abbreviated_wheel_core as core

# ── Page config ─────────────────────────────────────────────────────────
st.set_page_config(
    page_title="Abbreviated Wheel Generator",
    page_icon="🎯",
    layout="wide",
)

# ── Constants ───────────────────────────────────────────────────────────
# Pool/draw rules come from powerball_rules via the core module (Batch C).
LOTTO_MIN, LOTTO_MAX = core.LOTTO_MIN, core.LOTTO_MAX  # 1..LOTTO_POOL_SIZE
TICKET_SIZE = LOTTO_NUMBERS_PER_DRAW
PB_MIN, PB_MAX = core.PB_MIN, POWERBALL_MAX_NEW
# D (m16): canonical line pricing from settings — a Lotto-only line costs
# lotto_only_ticket_cost; adding Powerball costs the full ticket_cost
# (the surcharge is the difference). No more hardcoded inconsistent rates.
try:
    from settings import settings as _app_settings

    _LOTTO_ONLY_COST = _app_settings.lotto_only_ticket_cost
    _PB_LINE_COST = _app_settings.ticket_cost
except ImportError:  # standalone use without the app config
    _LOTTO_ONLY_COST, _PB_LINE_COST = 0.70, 1.50
DB_PATH = Path.cwd() / "data" / "lotto.db"


# ── Database helpers ────────────────────────────────────────────────────
# Thin cached wrappers over the pure core logic. Cache keys include the DB
# path so different databases never share cached statistics. All DB access
# is read-only (core opens mode=ro); the live DB is never written.
@st.cache_data(ttl=300)
def get_main_frequencies(db_path: str) -> Counter:
    return core.main_frequencies_from_db(db_path)


@st.cache_data(ttl=300)
def _hot_numbers_cached(db_path: str, top_n: int) -> list[int]:
    freq = get_main_frequencies(db_path)
    return core.rank_hot(freq, list(range(LOTTO_MIN, LOTTO_MAX + 1)))[:top_n]


def get_hot_numbers(top_n: int = 40) -> list[int]:
    return _hot_numbers_cached(str(DB_PATH.resolve()), top_n)


@st.cache_data(ttl=300)
def _hot_powerball_cached(db_path: str) -> int | None:
    return core.hot_powerball_from_db(db_path)


def get_hot_powerball() -> int | None:
    """Era-valid hot Powerball, or None when no valid PB history exists.

    C1 (M10): pre-launch pb=0 rows are excluded (powerball_rules era helpers
    in the core); never returns 0 and never substitutes a random number.
    """
    return _hot_powerball_cached(str(DB_PATH.resolve()))


# ── Pool generation ─────────────────────────────────────────────────────
def generate_pool(
    pool_size: int, strategy: str, include: list[int], exclude: list[int]
) -> list[int]:
    """Thin wrapper over the Batch C core (frequency-aware, dedupe-safe).

    C2 (M10): "cold" now ranks genuinely least-frequent numbers instead of
    'not in the hot set' (which was empty on full history and silently
    degenerated to random). C3: include is deduped/range/count-validated and
    the pool never contains duplicate numbers.
    """
    freq = get_main_frequencies(str(DB_PATH.resolve()))
    return core.generate_pool(pool_size, strategy, include, exclude, freq=freq)


# ── Core greedy set-cover algorithm ─────────────────────────────────────
def compute_coverage(
    ticket: tuple[int, ...], triggers: list[tuple[int, ...]], guarantee: int
) -> set[int]:
    tset = set(ticket)
    covered = set()
    for i, trig in enumerate(triggers):
        if len(tset & set(trig)) >= guarantee:
            covered.add(i)
    return covered


def greedy_set_cover(
    pool: list[int], guarantee: int, trigger_size: int, progress_bar=None
) -> list[tuple[int, ...]]:
    triggers = list(itertools.combinations(pool, trigger_size))
    all_tickets = list(itertools.combinations(pool, TICKET_SIZE))

    ticket_coverage = [compute_coverage(ticket, triggers, guarantee) for ticket in all_tickets]

    uncovered: set[int] = set(range(len(triggers)))
    selected: list[tuple[int, ...]] = []

    while uncovered:
        best_ticket = None
        best_cover = set()
        best_count = -1

        for ticket, coverage in zip(all_tickets, ticket_coverage, strict=False):
            new_cover = coverage & uncovered
            cnt = len(new_cover)
            if cnt > best_count:
                best_count = cnt
                best_cover = new_cover
                best_ticket = ticket

        if best_ticket is None or best_count == 0:
            st.warning(
                f"Could not cover {len(uncovered)} remaining triggers. Guarantee may be impossible."
            )
            break

        selected.append(best_ticket)
        uncovered -= best_cover

        if progress_bar is not None:
            progress = 1.0 - (len(uncovered) / len(triggers))
            progress_bar.progress(min(progress, 0.99), text=f"Selected {len(selected)} tickets...")

    if progress_bar is not None:
        progress_bar.empty()
    return selected


# ── Verification ────────────────────────────────────────────────────────
def verify_wheel(
    tickets: list[tuple[int, ...]],
    pool: list[int],
    guarantee: int,
    trigger_size: int,
    sims: int = 2000,
) -> tuple[bool, float, int]:
    hits = 0
    worst = TICKET_SIZE
    for _ in range(sims):
        trigger = random.sample(pool, trigger_size)
        tset = set(trigger)
        best = max(len(set(tick) & tset) for tick in tickets)
        if best >= guarantee:
            hits += 1
        worst = min(worst, best)
    return hits == sims, hits / sims, worst


# ── UI ──────────────────────────────────────────────────────────────────
st.title("🎯 Abbreviated Wheel Generator")
st.markdown("""
Generate **mathematically guaranteed** abbreviated wheels that cost a fraction of a full wheel.
Choose your pool, guarantee level, and let the greedy set-cover algorithm do the rest.
""")

with st.expander("ℹ️ What is an abbreviated wheel?", expanded=False):
    st.markdown("""
    An abbreviated wheel is a carefully chosen subset of all possible tickets from your number pool.

    | Guarantee | Meaning | Typical Cost |
    |-----------|---------|-------------|
    | **3 if 3** | Any 3 pool numbers drawn → at least 1 ticket matches 3 | ~$2–$7 |
    | **4 if 4** | Any 4 pool numbers drawn → at least 1 ticket matches 4 | ~$10–$40 |
    | **4 if 5** | Any 5 pool numbers drawn → at least 1 ticket matches 4 | ~$5–$15 |
    | **5 if 6** | All 6 drawn in pool → at least 1 ticket matches 5 | ~$30–$80 |

    **Important:** A guarantee is about the *worst case*, not profit. All wheels lose money long-term.
    """)

# ── Controls ────────────────────────────────────────────────────────────
col1, col2 = st.columns([1, 1])

with col1:
    st.subheader("Pool Settings")
    pool_size = st.slider(
        "Pool size",
        min_value=6,
        max_value=20,
        value=10,
        step=1,
        help="How many numbers to wheel (6–20). Larger = more tickets.",
    )

    strategy = st.selectbox(
        "Pool strategy",
        options=["random", "hot", "cold", "balanced"],
        format_func=lambda x: {
            "random": "🎲 Random",
            "hot": "🔥 Hot (most frequent historically)",
            "cold": "❄️ Cold (least frequent historically)",
            "balanced": "⚖️ Balanced (spread across ranges)",
        }[x],
    )

    include_str = st.text_input(
        "Force-include numbers (comma-separated)",
        placeholder="e.g. 7, 14, 21",
        help="These numbers will always be in your pool.",
    )
    exclude_str = st.text_input(
        "Exclude numbers (comma-separated)",
        placeholder="e.g. 1, 2, 3",
        help="These numbers will never be in your pool.",
    )

with col2:
    st.subheader("Guarantee & Powerball")
    guarantee = st.selectbox(
        "Guarantee level",
        options=["3 if 3", "4 if 4", "4 if 5", "5 if 6"],
        index=1,
        help="The mathematical promise your wheel makes.",
    )

    pb_option = st.radio(
        "Powerball",
        options=["None", "Hot number", "Fixed number", "Random"],
        horizontal=True,
    )
    powerball = None
    if pb_option == "Fixed number":
        powerball = st.number_input("Fixed Powerball", min_value=1, max_value=PB_MAX, value=7)
    elif pb_option == "Hot number":
        powerball = get_hot_powerball()
        if powerball is None:
            st.caption("Hot Powerball: **no data** (no era-valid Powerball history)")
        else:
            st.caption(f"Hot Powerball: **{powerball}**")
    elif pb_option == "Random":
        powerball = random.randint(PB_MIN, PB_MAX)
        st.caption(f"Random Powerball: **{powerball}**")

    verify = st.toggle(
        "Run Monte-Carlo verification",
        value=True,
        help="Simulates 2,000 random draws to confirm the guarantee holds.",
    )

# ── Parse inputs ────────────────────────────────────────────────────────
include = []
exclude = []
input_error = None
try:
    if include_str:
        include = core.dedupe_numbers(core.parse_number_list(include_str))
    if exclude_str:
        exclude = core.dedupe_numbers(core.parse_number_list(exclude_str))
    core.validate_numbers(include, "Force-include numbers")
    core.validate_numbers(exclude, "Exclude numbers")
except ValueError as e:
    input_error = str(e)
    st.error(input_error)

# ── Generation ──────────────────────────────────────────────────────────
st.divider()

if st.button("🚀 Generate Wheel", type="primary", use_container_width=True):
    if input_error:
        # Invalid force-include/exclude input: clear error above, no generation.
        st.stop()
    if len(include) > pool_size:
        st.error(f"Cannot force-include {len(include)} numbers in a pool of {pool_size}.")
        st.stop()

    try:
        with st.spinner("Building pool..."):
            pool = generate_pool(pool_size, strategy, include, exclude)

        g_match, g_trig = {
            "3 if 3": (3, 3),
            "4 if 4": (4, 4),
            "4 if 5": (4, 5),
            "5 if 6": (5, 6),
        }[guarantee]

        st.info(f"Pool: {pool}  |  Guarantee: {g_match} if {g_trig}")

        progress_bar = st.progress(0, text="Computing coverage matrix...")
        start = time.time()
        tickets = greedy_set_cover(pool, g_match, g_trig, progress_bar=progress_bar)
        elapsed = time.time() - start

        full_count = len(list(itertools.combinations(pool, TICKET_SIZE)))
        reduction = (len(tickets) / full_count * 100) if full_count else 0
        line_cost = _PB_LINE_COST if powerball is not None else _LOTTO_ONLY_COST
        cost = len(tickets) * line_cost

        # ── Metrics ─────────────────────────────────────────────────────
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Tickets", len(tickets))
        m2.metric("Full wheel size", full_count)
        m3.metric("Reduction", f"{100 - reduction:.1f}%")
        m4.metric("Cost per draw", f"${cost:.2f}")

        st.caption(f"Generation time: {elapsed:.2f}s")

        # ── Verification ────────────────────────────────────────────────
        if verify:
            with st.spinner("Running Monte-Carlo verification (2,000 sims)..."):
                passed, ratio, worst = verify_wheel(tickets, pool, g_match, g_trig)
            if passed:
                st.success("✅ Verification passed — guarantee holds in all 2,000 simulations.")
            else:
                st.warning(
                    f"⚠️ Verification: guarantee held in {ratio*100:.1f}% of simulations. Worst match: {worst}."
                )
            st.caption(f"Coverage ratio: {ratio*100:.2f}% | Worst-case best-match: {worst}")

        # ── Ticket display ──────────────────────────────────────────────
        st.subheader("Your tickets")

        ticket_data = []
        for i, t in enumerate(tickets, 1):
            nums = " ".join(f"{n:02d}" for n in t)
            pb = str(powerball) if powerball is not None else "—"
            ticket_data.append({"#": i, "Numbers": nums, "PB": pb})

        st.dataframe(ticket_data, use_container_width=True, hide_index=True)

        # ── Download ────────────────────────────────────────────────────
        output_lines = [
            f"Abbreviated Wheel: {g_match} if {g_trig}",
            f"Pool ({len(pool)} numbers): {pool}",
            f"Strategy: {strategy}",
            f"Tickets: {len(tickets)}  (full wheel: {full_count})",
            f"Reduction: {100 - reduction:.1f}% cheaper than full wheel",
            f"Cost per draw: ${cost:.2f}",
        ]
        if powerball is not None:
            output_lines.append(f"Powerball: {powerball}")
        output_lines.append("-" * 50)

        for i, t in enumerate(tickets, 1):
            nums = " ".join(f"{n:02d}" for n in t)
            pb = f"  PB:{powerball}" if powerball is not None else ""
            output_lines.append(f"Ticket {i:3d}: {nums}{pb}")

        wheel_text = "\n".join(output_lines)

        col_d1, col_d2 = st.columns([1, 3])
        with col_d1:
            st.download_button(
                label="📥 Download wheel (.txt)",
                data=wheel_text,
                file_name=f"wheel_abbrev_{g_match}if{g_trig}_pool{len(pool)}.txt",
                mime="text/plain",
            )

        # ── Visual: number coverage heatmap ─────────────────────────────
        st.subheader("Number coverage")
        st.markdown("Shows how many tickets each pool number appears in.")

        coverage = Counter()
        for t in tickets:
            coverage.update(t)

        heat_data = []
        for n in pool:
            heat_data.append({"Number": n, "Appearances": coverage.get(n, 0)})

        st.bar_chart(
            {row["Number"]: row["Appearances"] for row in heat_data}, use_container_width=True
        )

    except Exception as e:
        st.error(f"Error generating wheel: {e}")
        st.exception(e)
