"""Probe 3: _record_stat commit bug, insert_draw validation holes, csv_importer holes."""
import io, os, sys, contextlib, sqlite3
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.chdir(Path(__file__).resolve().parent)

import database_engine, database, data_pipeline

# ---- _record_stat: commit outside the context manager ----
tmp = Path("tmp_stats.db")
if tmp.exists(): tmp.unlink()
eng2 = database_engine.create_engine(f"sqlite:///{tmp.resolve()}")
database_engine.get_engine = lambda: eng2
data_pipeline.get_engine = lambda: eng2   # module-level binding used by DataFetcher
f = data_pipeline.DataFetcher()
err = None
try:
    f._record_stat("api", "2026-01-01", True)
except Exception as e:
    err = f"{type(e).__name__}: {e}"
con = sqlite3.connect(tmp)
n = con.execute("SELECT COUNT(*) FROM pipeline_stats").fetchone()[0]
con.close()
print("=== _record_stat ===")
print("  exception raised:", err)
print("  rows persisted:", n, "(expected 1) ->", "BUG CONFIRMED" if n == 0 else "ok")

# ---- insert_draw validation holes ----
tmp2 = Path("tmp_insert.db")
if tmp2.exists(): tmp2.unlink()
eng3 = database_engine.create_engine(f"sqlite:///{tmp2.resolve()}")
database.get_engine = lambda: eng3
database.initialize_database()
cases = [
    ("out-of-range 99", "2026-01-03", [1, 2, 3, 4, 5, 99], 7, 5),
    ("duplicate numbers", "2026-01-07", [1, 1, 2, 3, 4, 5], 7, 5),
    ("bonus in main", "2026-01-10", [1, 2, 3, 4, 5, 6], 6, 5),
    ("pb=99", "2026-01-14", [1, 2, 3, 4, 5, 6], 7, 99),
    ("pb=14 in 2020 (era)", "2020-01-01", [1, 2, 3, 4, 5, 6], 7, 14),
    ("only 3 numbers", "2026-01-17", [1, 2, 3], 7, 5),
]
print("\n=== insert_draw accepts invalid draws? ===")
# C4 fix (audit 2026-12-15): insert_draw now validates via validate_draw and
# raises ValueError for invalid draws. Rejection of every case = not-repro.
accepted = 0
for label, d, nums, b, pb in cases:
    try:
        rid = database.insert_draw(d, nums, b, pb)
        accepted += 1
        print(f"  {label}: inserted_id={rid}")
    except ValueError as e:
        print(f"  {label}: REJECTED (ValueError: {e})")
print(f"  [{'CONFIRMED' if accepted else 'not-repro'}] insert_draw accepts invalid draws: {accepted}/{len(cases)} accepted")
con = sqlite3.connect(tmp2)
con.execute("INSERT INTO draws (draw_id, draw_date, numbers, bonus, powerball) VALUES (900,'2026-01-21','1,2,x,4,5,6',7,5)")
con.commit(); con.close()
all_d = database.fetch_all_draws()
print("  fetch_all_draws rows:", len(all_d), "| corrupt row silently dropped:",
      not any(d['draw_date'] == '2026-01-21' for d in all_d))

# ---- csv_importer ----
import csv_importer
print("\n=== csv_importer._parse_numbers ===")
print("  '1,2,3,4,5,-6'  ->", csv_importer._parse_numbers("1,2,3,4,5,-6"))
print("  '1,1,2,3,4,5'   ->", csv_importer._parse_numbers("1,1,2,3,4,5"))
print("  '1,2,3,4,5,abc' ->", csv_importer._parse_numbers("1,2,3,4,5,abc"))

csvfile = Path("bad_import.csv")
csvfile.write_text("Date,Numbers,Bonus,Powerball\n"
                   "13/13/2025,\"1,2,3,4,5,6\",7,5\n"
                   "01/02/2025,\"7,8,9,10,11,12\",13,6\n"
                   "2026-02-07,\"1,1,2,3,4,5\",7,5\n"
                   "2026-02-11,\"1,2,3,4,5,41\",7,5\n")
tmp3 = Path("tmp_csv_fresh.db")
if tmp3.exists(): tmp3.unlink()
csv_importer.DB_PATH = str(tmp3)
with contextlib.redirect_stdout(io.StringIO()):
    n = csv_importer.import_csv(str(csvfile), auto=True)
con = sqlite3.connect(tmp3)
rows = con.execute("SELECT draw_date, numbers, bonus, powerball FROM draws ORDER BY draw_date").fetchall()
con.close()
print(f"\n  FRESH DB (CHECK constraints): imported={n}")
for r in rows: print("   ", r)
tmp4 = Path("tmp_csv_existing.db")
if tmp4.exists(): tmp4.unlink()
con = sqlite3.connect(tmp4)
con.execute("CREATE TABLE draws (draw_id INTEGER PRIMARY KEY, draw_date TEXT NOT NULL UNIQUE, numbers TEXT NOT NULL, bonus INTEGER NOT NULL, powerball INTEGER NOT NULL)")
con.commit(); con.close()
csv_importer.DB_PATH = str(tmp4)
with contextlib.redirect_stdout(io.StringIO()):
    n = csv_importer.import_csv(str(csvfile), auto=True)
con = sqlite3.connect(tmp4)
rows = con.execute("SELECT draw_date, numbers, bonus, powerball FROM draws ORDER BY draw_date").fetchall()
con.close()
print(f"  EXISTING DB (no CHECKs, like live DB): imported={n}")
for r in rows: print("   ", r)
print("\nDONE")
