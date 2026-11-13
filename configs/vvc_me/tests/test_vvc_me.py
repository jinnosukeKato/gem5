"""
test_vvc_me.py
トレースの読み書き (me_trace.py) と、gem5 での再生 (run.py + PipelinedTracePlayer) のテスト。

実行 (gem5 のディレクトリで):
  python3 -m unittest discover -s configs/vvc_me/tests -v

  * 結合テストは build/NULL/gem5.opt を使う (環境変数 GEM5 で別のバイナリを指定できる)。
    バイナリがなければ結合テストはスキップする
"""

import os
import random
import subprocess
import sys
import tempfile
import unittest
from collections import OrderedDict
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_DIR = HERE.parent
GEM5_ROOT = CONFIG_DIR.parent.parent
sys.path.insert(0, str(CONFIG_DIR))

from me_trace import (  # noqa: E402
    FME,
    IME,
    LINE_BYTES,
    NO_NEXT,
    NO_PRED,
    RECORD,
    TraceRecord,
    build_records,
    read_trace,
    write_trace,
)

GEM5 = Path(os.environ.get("GEM5", GEM5_ROOT / "build" / "NULL" / "gem5.opt"))
RUN_PY = CONFIG_DIR / "run.py"

# 768KiB / 64B / 12-way = 1024 セット。セット番号 = (addr >> 6) & 1023 (gem5 の既定の索引)
SMALL_CACHE = ("768KiB", 12)
N_SETS = 1024
SAME_SET_STRIDE = N_SETS * LINE_BYTES  # この間隔のアドレスは同じセットに入る


# ---------------------------------------------------------------------------
# トレースの読み書き
# ---------------------------------------------------------------------------
class TraceFormatTest(unittest.TestCase):
    def test_record_size_matches_cpp_fields(self):
        # uint32 + uint8 + uint64 + uint64 + uint32 + uint32 (詰め物なし)
        self.assertEqual(RECORD.size, 4 + 1 + 8 + 8 + 4 + 4)

    def test_roundtrip(self):
        recs = [
            TraceRecord(0, IME, 0x0, 2, 7, 0),
            TraceRecord(0, FME, 0x40, NO_NEXT, 9, 1),
            TraceRecord(3, IME, 0xFFFFFFC0, NO_NEXT, (1 << 32) - 1, 2),
        ]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.bin")
            self.assertEqual(write_trace(path, recs), 3)
            self.assertEqual(os.path.getsize(path), 3 * RECORD.size)
            self.assertEqual(list(read_trace(path)), recs)

    def test_build_records_next_access(self):
        recs = build_records([(0, IME, 0x0), (0, IME, 0x40), (1, FME, 0x0), (2, IME, 0x40)])
        self.assertEqual([r.seq for r in recs], [0, 1, 2, 3])
        # ライン 0x0 の次は seq 2、ライン 0x40 の次は seq 3、それ以降はなし
        self.assertEqual([r.min_next_acc for r in recs], [2, 3, NO_NEXT, NO_NEXT])

    def test_build_records_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            build_records([(0, IME, 0x10)])  # 64B 境界でない
        with self.assertRaises(ValueError):
            build_records([(1, IME, 0x0), (0, IME, 0x40)])  # スロットが逆順
        with self.assertRaises(ValueError):
            build_records([(0, 0, 0x0)])  # 不明なステージ


# ---------------------------------------------------------------------------
# gem5 での再生
# ---------------------------------------------------------------------------
def parse_stats(path: Path) -> "OrderedDict[str, float]":
    """stats.txt を {統計名: 値} にする (最初の統計ブロックだけ)"""
    out: "OrderedDict[str, float]" = OrderedDict()
    for line in path.read_text().splitlines():
        if line.startswith("---------- End"):
            break
        parts = line.split()
        if len(parts) >= 2 and not line.startswith("-"):
            try:
                out[parts[0]] = float(parts[1])
            except ValueError:
                pass
    return out


def reference_lru_misses(addrs, n_sets: int, ways: int) -> int:
    """セットアソシアティブ LRU のミス数 (gem5 と同じ索引: (addr >> 6) mod セット数)"""
    sets = [[] for _ in range(n_sets)]  # 先頭が最新
    misses = 0
    for a in addrs:
        line = a // LINE_BYTES
        s = sets[line % n_sets]
        if line in s:
            s.remove(line)
        else:
            misses += 1
            if len(s) >= ways:
                s.pop()
        s.insert(0, line)
    return misses


class Gem5TestBase(unittest.TestCase):
    """gem5 を走らせる共通の手順"""

    def run_gem5(self, accesses=None, records=None, extra=()):
        """トレースを書いて gem5 を走らせ、(終了コード, 出力, 統計) を返す"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        trace = os.path.join(tmp.name, "trace.bin")
        write_trace(trace, records if records is not None else build_records(accesses))
        outdir = os.path.join(tmp.name, "m5out")
        cmd = [str(GEM5), "-d", outdir, str(RUN_PY), "--trace", trace, *extra]
        proc = subprocess.run(cmd, cwd=GEM5_ROOT, capture_output=True, text=True, timeout=300)
        stats_path = Path(outdir) / "stats.txt"
        stats = parse_stats(stats_path) if stats_path.exists() else {}
        return proc.returncode, proc.stdout + proc.stderr, stats

    def assert_ok(self, code, log):
        self.assertEqual(code, 0, log)
        self.assertIn("trace finished", log)


@unittest.skipUnless(GEM5.exists(), f"gem5 binary not found: {GEM5}")
class Gem5PlayerTest(Gem5TestBase):

    def test_counts_requests_and_slots(self):
        acc = [
            (0, IME, 0x0), (0, IME, 0x40), (0, FME, 0x80),
            (1, IME, 0x0), (1, FME, 0x40),
            (2, IME, 0x1000),
        ]
        code, log, st = self.run_gem5(acc)
        self.assert_ok(code, log)
        self.assertEqual(st["system.player.requests::IME"], 4)
        self.assertEqual(st["system.player.requests::FME"], 2)
        self.assertEqual(st["system.player.slots"], 3)
        self.assertEqual(st["system.player.slotCycles::samples"], 3)
        self.assertEqual(st["system.refcache.demandAccesses::total"], 6)

    def test_reuse_across_slots_hits(self):
        # 同じスロット内では ステージ間で同じラインを読まない (MSHR での合流を避ける)。
        # 容量に余裕があるので、ミス = 初回参照、ヒット = 2 回目以降
        lines = [i * LINE_BYTES for i in range(20)]
        acc = []
        for slot in range(5):
            acc += [(slot, IME, a) for a in lines[:10]]
            acc += [(slot, FME, a) for a in lines[10:]]
        code, log, st = self.run_gem5(acc, extra=["--cache-size", SMALL_CACHE[0], "--assoc", str(SMALL_CACHE[1])])
        self.assert_ok(code, log)
        self.assertEqual(st["system.refcache.demandMisses::total"], 20)
        self.assertEqual(st["system.refcache.demandHits::total"], len(acc) - 20)

    def test_lru_matches_reference_model(self):
        # 1 セットに 12 ウェイより多いラインを入れて、追い出しの順番まで確かめる。
        # 未完了数を 1 にして、トレースの順番どおりにキャッシュへ届くようにする
        ring = [i * SAME_SET_STRIDE for i in range(14)]  # 全部セット 0
        pattern = ring[:12] * 2 + ring + ring[:6] + ring[::-1]
        acc = [(i, IME, a) for i, a in enumerate(pattern)]
        expected = reference_lru_misses(pattern, N_SETS, SMALL_CACHE[1])
        code, log, st = self.run_gem5(
            acc,
            extra=["--cache-size", SMALL_CACHE[0], "--assoc", str(SMALL_CACHE[1]), "--max-outstanding", "1", "1"],
        )
        self.assert_ok(code, log)
        self.assertGreater(st["system.refcache.replacements"], 0)
        self.assertEqual(st["system.refcache.demandMisses::total"], expected)
        self.assertEqual(st["system.refcache.demandHits::total"], len(pattern) - expected)

    def test_same_dram_row_gives_row_hits(self):
        # RoRaBaCoCh では 先頭 8KB (128 ライン) が同じ ランク/バンク/行。逐次に読めば 2 本目から行ヒット
        acc = [(0, IME, i * LINE_BYTES) for i in range(16)]
        code, log, st = self.run_gem5(acc, extra=["--max-outstanding", "1", "1"])
        self.assert_ok(code, log)
        self.assertEqual(st["system.mem_ctrl.dram.readBursts"], 16)
        self.assertEqual(st["system.mem_ctrl.dram.readRowHits"], 15)

    def test_unsorted_trace_is_rejected(self):
        recs = [TraceRecord(1, IME, 0x0, NO_NEXT, 0, 0), TraceRecord(0, IME, 0x40, NO_NEXT, 0, 1)]
        code, log, _ = self.run_gem5(records=recs)
        self.assertNotEqual(code, 0)
        self.assertIn("not sorted by slot", log)

    def test_unknown_stage_is_rejected(self):
        code, log, _ = self.run_gem5(records=[TraceRecord(0, 0, 0x0, NO_NEXT, 0, 0)])
        self.assertNotEqual(code, 0)
        self.assertIn("unknown stage", log)

    def test_non_power_of_two_sets_is_rejected(self):
        # 3MiB / 64B / 8-way = 6144 セット (2 のべき乗でない)
        code, log, _ = self.run_gem5([(0, IME, 0x0)], extra=["--cache-size", "3MiB", "--assoc", "8"])
        self.assertNotEqual(code, 0)
        self.assertIn("power of two", log)


@unittest.skipUnless(GEM5.exists(), f"gem5 binary not found: {GEM5}")
class Gem5DeadlineTest(Gem5TestBase):
    """--slot-cycles: 実時間の日程でスロットを始め、締め切りで打ち切る"""

    CLOCK_TICKS = 1667  # 600MHz の 1 サイクル [tick]

    def deadline_counts(self, st):
        get = lambda k: st.get(f"system.player.{k}::IME", 0) + st.get(f"system.player.{k}::FME", 0)
        return get("deadlineOnTime"), get("deadlineLate"), get("deadlineDropped")

    def test_without_schedule_all_on_time(self):
        acc = [(0, IME, 0x0), (1, IME, 0x40), (2, FME, 0x80)]
        code, log, st = self.run_gem5(acc)
        self.assert_ok(code, log)
        self.assertEqual(self.deadline_counts(st), (3, 0, 0))
        self.assertEqual(st["system.player.slotsTruncated"], 0)

    def test_slots_start_on_schedule(self):
        # 許容処理時間に十分な余裕があれば全部締め切りに間に合い、スロット k は k × 許容処理時間 の時刻に始まる
        period = 5000
        acc = [(k, IME, k * LINE_BYTES) for k in range(4)]
        code, log, st = self.run_gem5(acc, extra=["--slot-cycles", str(period)])
        self.assert_ok(code, log)
        self.assertEqual(self.deadline_counts(st), (4, 0, 0))
        self.assertEqual(st["system.player.slots"], 4)
        self.assertEqual(st["system.player.slotsTruncated"], 0)
        # 最後のスロット (k = 3) は 3 × 許容処理時間 より前には始まらない
        self.assertGreaterEqual(st["simTicks"], 3 * period * self.CLOCK_TICKS)
        self.assertLess(st["simTicks"], 4 * period * self.CLOCK_TICKS)

    def test_late_slot_is_not_cut_off_and_delay_is_not_carried(self):
        # 打ち切らない (既定): スロット 0 は許容処理時間を超えるが要求は全部出す。超えた分は late。
        # スロット 1 は スロット 0 が終わり次第始まり、締め切りは自分の開始から測るので間に合う
        period = 300
        acc = [(0, IME, i * 4096) for i in range(40)] + [(1, IME, 0x80000)]
        code, log, st = self.run_gem5(acc, extra=["--slot-cycles", str(period), "--max-outstanding", "1", "1"])
        self.assert_ok(code, log)
        on_time, late, dropped = self.deadline_counts(st)
        self.assertEqual(dropped, 0)
        self.assertEqual(on_time + late, len(acc))
        self.assertGreater(late, 0)
        self.assertEqual(st["system.player.slotsOverBudget"], 1)  # スロット 0 だけ
        self.assertEqual(st["system.player.slotsTruncated"], 0)
        self.assertEqual(st["system.refcache.demandAccesses::total"], len(acc))

    def test_deadline_cuts_off_slot(self):
        # 未完了 1 本で DRAM から 40 本読むスロットは 300 サイクルでは終わらない → 打ち切り。
        # 出せなかった要求は dropped、出したが返っていない要求は late。次のスロットは日程どおりに始まり間に合う
        period = 300
        acc = [(0, IME, i * 4096) for i in range(40)] + [(1, IME, 0x80000)]
        code, log, st = self.run_gem5(
            acc, extra=["--slot-cycles", str(period), "--max-outstanding", "1", "1", "--truncate"]
        )
        self.assert_ok(code, log)
        on_time, late, dropped = self.deadline_counts(st)
        self.assertEqual(on_time + late + dropped, len(acc))
        self.assertGreater(dropped, 0)
        self.assertEqual(late, 1)  # 締め切りの時点で 1 本だけ出ていた
        self.assertEqual(st["system.player.slotsTruncated"], 1)
        self.assertEqual(st["system.player.slots"], 2)
        # 打ち切った要求はキャッシュに届かない
        self.assertEqual(st["system.refcache.demandAccesses::total"], on_time + late)
        self.assertEqual(st["system.player.requests::IME"], on_time + late)


# ---------------------------------------------------------------------------
# 置換ポリシ (最適置換 / 提案手法)
# ---------------------------------------------------------------------------
def reference_misses(recs, n_sets, ways, policy, protect=True):
    """MeMinRP / MeMotionRP / LRU と同じ規則のセットアソシアティブ・キャッシュ (逐次)"""
    sets = [dict() for _ in range(n_sets)]  # line -> [last_t, last_slot, val]
    worst = float("inf")
    misses = 0
    for t, r in enumerate(recs):
        line = r.addr // LINE_BYTES
        st = sets[line % n_sets]
        now = r.slot
        val = r.min_next_acc if policy == "min" else r.mv_pred_next_slot
        if line not in st:
            misses += 1
            if len(st) >= ways:
                def score(e):
                    last_t, last_slot, v = e
                    if policy == "lru":
                        return 0
                    if policy == "min":
                        return v
                    if protect and last_slot + 1 >= now:
                        return 0
                    if v == NO_PRED or v < now:
                        return worst
                    return v - now
                victim = max(st, key=lambda k: (score(st[k]), -st[k][0]))
                del st[victim]
        st[line] = [t, now, val]
    return misses


@unittest.skipUnless(GEM5.exists(), f"gem5 binary not found: {GEM5}")
class Gem5PolicyTest(Gem5TestBase):
    SEQ = ["--cache-size", SMALL_CACHE[0], "--assoc", str(SMALL_CACHE[1]), "--max-outstanding", "1", "1"]

    def random_records(self, seed, n=600, lines=40, slots=60):
        """少数のセットに集中したアクセス (追い出しが起きる) と、ランダムな予測スロット"""
        rng = random.Random(seed)
        addrs = [((i % 3) + (i // 3) * N_SETS) * LINE_BYTES for i in range(lines)]  # セット 0〜2
        acc = sorted(((rng.randrange(slots), IME, rng.choice(addrs)) for _ in range(n)), key=lambda a: a[0])
        recs = build_records(acc)
        out = []
        for r in recs:
            pred = NO_PRED if rng.random() < 0.15 else r.slot + rng.randrange(0, 20)
            out.append(TraceRecord(r.slot, r.stage, r.addr, r.min_next_acc, pred, r.seq))
        return out

    def check_policy(self, recs, policy, extra=()):
        code, log, st = self.run_gem5(records=recs, extra=[*self.SEQ, "--repl", policy, *extra])
        self.assert_ok(code, log)
        return st["system.refcache.demandMisses::total"]

    def test_min_matches_reference(self):
        for seed in range(3):
            recs = self.random_records(seed)
            got = self.check_policy(recs, "min")
            self.assertEqual(got, reference_misses(recs, N_SETS, SMALL_CACHE[1], "min"), f"seed {seed}")

    def test_min_beats_lru(self):
        recs = self.random_records(7)
        self.assertLessEqual(self.check_policy(recs, "min"), self.check_policy(recs, "lru"))

    def test_motion_matches_reference(self):
        for seed in range(3):
            recs = self.random_records(seed)
            for extra, kw in (((), {}), (("--no-protect",), {"protect": False})):
                got = self.check_policy(recs, "mv", extra)
                self.assertEqual(got, reference_misses(recs, N_SETS, SMALL_CACHE[1], "mv", **kw), f"seed {seed} {extra}")

    def test_motion_evicts_expired_prediction_first(self):
        # セット 0 に 12 ウェイ分入れる。ライン 0 だけ予測が過去 (スロット 0)、他は遠い未来。
        # 13 本目を入れると ライン 0 が追い出され、最後に読むとミスになる (保護しない設定)
        ways = SMALL_CACHE[1]
        lines = [i * SAME_SET_STRIDE for i in range(ways + 1)]
        recs = [TraceRecord(0, IME, lines[0], NO_NEXT, 0, 0)]
        recs += [TraceRecord(0, IME, a, NO_NEXT, 1000, i + 1) for i, a in enumerate(lines[1:ways])]
        recs += [TraceRecord(5, IME, lines[ways], NO_NEXT, 1000, ways), TraceRecord(6, IME, lines[0], NO_NEXT, 1000, ways + 1)]
        misses = self.check_policy(recs, "mv", ["--no-protect"])
        self.assertEqual(misses, ways + 2)  # 初回の 13 本 + 追い出されたライン 0
        # LRU でもライン 0 (最も古い) が追い出されるので同じ。予測が遠いのが ライン 0 だけなら LRU と結果が分かれる
        recs2 = [TraceRecord(0, IME, lines[0], NO_NEXT, 6, 0)]
        recs2 += [TraceRecord(0, IME, a, NO_NEXT, NO_PRED, i + 1) for i, a in enumerate(lines[1:ways])]
        recs2 += [TraceRecord(5, IME, lines[ways], NO_NEXT, 1000, ways), TraceRecord(6, IME, lines[0], NO_NEXT, 1000, ways + 1)]
        self.assertEqual(self.check_policy(recs2, "mv", ["--no-protect"]), ways + 1)  # ライン 0 は残る
        self.assertEqual(self.check_policy(recs2, "lru"), ways + 2)


if __name__ == "__main__":
    unittest.main()
