# vvc_me: 動き探索の参照キャッシュの gem5 評価

パイプライン化された VVC エンコーダの動き探索 (IME / FME) の参照読み出しを gem5 で再生し、
参照キャッシュの置換ポリシ (LRU / 最適置換 / 提案手法) を DDR4 込みで比較するための一式。

```
VTM のログ ──(vvc_tracegen.gen_gem5_trace)──▶ <seq>_gem5.bin ──▶ PipelinedTracePlayer ─▶ Cache ─▶ SystemXBar ─▶ MemCtrl (DDR4_2400_16x4)
 <seq>.bin, <seq>_mv.bin                                  (src/vvc_me)        置換ポリシ: LRURP / MeMinRP / MeMotionRP
```

## ファイル

| 場所 | 内容 |
|---|---|
| `src/vvc_me/pipelined_trace_player.{hh,cc}` | トレースプレイヤー (SimObject `PipelinedTracePlayer`) |
| `src/vvc_me/me_replacement_policies.{hh,cc}` | 置換ポリシ `MeMinRP` (最適置換) / `MeMotionRP` (提案手法) |
| `src/vvc_me/me_access_ext.hh` | トレースのレコード `TraceFormat` と、要求に付ける拡張 `MeAccessExtension` |
| `configs/vvc_me/run.py` | 組み立てスクリプト |
| `configs/vvc_me/me_trace.py` | トレースの読み書き (標準ライブラリだけ) |
| `configs/vvc_me/tests/test_vvc_me.py` | テスト |
| (親リポジトリ) `tracegen/` (`vvc_tracegen.gen_gem5_trace`) | VTM のログ → gem5 用トレース。提案手法の予測 (`vvc_tracegen.predictor`) もここ |

## 1. ビルド

```bash
scons build/NULL/gem5.opt -j 8      # CPU のモデルは使わないので NULL で十分
```

キャッシュのセット数 (容量 / 64B / ウェイ数) は 2 のべき乗である必要がある (gem5 の制約)。
2560KiB / 5MiB は **10 ウェイ** で 4096 / 8192 セットになる。

## 2. トレースを作る (親リポジトリで)

```bash
# 6 本まとめて (エンコード済みなら)
./scripts/run_pipeline.sh --skip-encode --skip-gem5
# 1 本だけ
uv run --project tracegen python -m vvc_tracegen.gen_gem5_trace \
    build/s201.bin --mv-log build/s201_mv.bin -o build/s201_gem5.bin
```

| `gen_gem5_trace` の引数 | 既定 | 意味 |
|---|---|---|
| `log_file` | (必須) | VTM のメモリアクセスログ (`<seq>.bin`) |
| `--mv-log` | なし | 動きベクトルログ (`<seq>_mv.bin`)。省略すると予測は幾何だけ |
| `-o` | (必須) | 出力 (`<seq>_gem5.bin`) |
| `--margin` | 32 | 予測の探索窓のマージン [画素] |
| `--motion-threshold` | 0 | これより小さい動きは補正しない [画素] |
| `--order` | interleave | スロット内の並び (= 最適置換の論理順)。`interleave`: IME と FME を 1 件ずつ交互 / `stage`: IME を全部 → FME を全部 |

### トレースの形式 (29B / レコード、詰め物なし、リトルエンディアン)

| フィールド | 型 | 内容 |
|---|---|---|
| `slot` | uint32 | パイプラインのスロット。スロット k で IME(CTU k) と FME(CTU k−1)。ファイルはこの昇順 |
| `stage` | uint8 | 1 = IME, 2 = FME (VTM のログと同じ番号) |
| `addr` | uint64 | 64B 境界のバイトアドレス (RoRaBaCoCh、8×6 画素のタイル、128×48 画素で 1 行) |
| `min_next_acc` | uint64 | 最適置換用: 同じラインの次のアクセスの `seq` (なし = 2^64−1) |
| `mv_pred_next_slot` | uint32 | 提案手法用: 動きから予測した次の使用スロット (なし = 2^32−1) |
| `seq` | uint32 | 通し番号 (最適置換の基準になる論理順。既定ではスロット内で IME と FME が交互) |

## 3. 走らせる

```bash
build/NULL/gem5.opt -d m5out/s201_2560KiB_lru   configs/vvc_me/run.py --trace ../build/s201_100_gem5.bin --cache-size 2560KiB --assoc 10 --repl lru
build/NULL/gem5.opt -d m5out/s201_2560KiB_drrip configs/vvc_me/run.py --trace ../build/s201_100_gem5.bin --cache-size 2560KiB --assoc 10 --repl drrip
build/NULL/gem5.opt -d m5out/s201_2560KiB_mv    configs/vvc_me/run.py --trace ../build/s201_100_gem5.bin --cache-size 2560KiB --assoc 10 --repl mv
build/NULL/gem5.opt -d m5out/s201_2560KiB_min   configs/vvc_me/run.py --trace ../build/s201_100_gem5.bin --cache-size 2560KiB --assoc 10 --repl min

# IPSJ89 用の集計・作図は親リポジトリの scripts/ipsj89.py を使用
#   uv run ../scripts/ipsj89.py
```

### run.py の引数

| 引数 | 既定 | 意味 |
|---|---|---|
| `--trace` | (必須) | トレース |
| `--clock` | 600MHz | プレイヤーとキャッシュのクロック |
| `--cache-size` | 2560KiB | 参照キャッシュの容量 |
| `--assoc` | 10 | ウェイ数 |
| `--tag-latency` / `--data-latency` / `--response-latency` | 2 / 6 / 2 | キャッシュのレイテンシ [サイクル] |
| `--mshrs` | 32 | キャッシュが同時に待てるミスの数 |
| `--tgts-per-mshr` | 8 | 1 つの MSHR に合流できる要求の数 |
| `--max-outstanding IME FME` | 16 16 | ステージごとの未完了の上限 (出したがまだ返っていない要求の数) |
| `--issue-width IME FME` | 1 1 | ステージごとの 1 サイクルの発行数 (1 件 = 64B) |
| `--slot-cycles` | 0 | 1 スロットの許容処理時間 [サイクル] (0 = 日程なし) |
| `--repl` | lru | 置換ポリシ: `lru` / `drrip` (gem5 組み込み。RRPV 2 ビット、ヒットで 0、BRRIP の遠い挿入は 97%、見本 32 セットずつのデュエリング) / `min` (最適置換) / `mv` (提案手法) |

DRAM は `DDR4_2400_16x4` (2 ランク、16 バンク = 4 バンクグループ、行 8KB)、`addr_mapping = RoRaBaCoCh`、1 チャネル、データは保持しない (`null`)。

## 4. モデル

### PipelinedTracePlayer
- スロット k のレコード (IME(CTU k) と FME(CTU k−1)) をステージごとのキューに積み、各サイクル、ステージごとに `issue_width` 件まで、未完了が `max_outstanding` 未満の範囲で 64B の読み出しを出す
- スロットの要求が全部返ったら次のスロットへ進む (バリア)。これは
  「IME(c) は左隣 IME(c−1) の完了を待つ」「IME と FME の間にバッファなし (FME が受け取れなければ IME がストール)」
  「演算時間なし」の条件のパイプラインと、タイミングが同じになる
- 演算時間はモデルに入れていない。実行時間 (`simSeconds`、スロットのサイクル数) は比でだけ見る

| パラメータ (`PipelinedTracePlayer`) | 意味 |
|---|---|
| `trace_file` | トレース |
| `max_outstanding` | ステージごとの未完了の上限 `[IME, FME]` |
| `issue_width` | ステージごとの 1 サイクルの発行数 `[IME, FME]` |
| `slot_cycles` | 1 スロットの許容処理時間 [サイクル] (0 = 日程なし) |

| 統計 (`system.player.`) | 意味 |
|---|---|
| `requests::IME` / `requests::FME` | 要求数 |
| `slots` | 処理したスロット数 |
| `slotCycles` | 1 スロットにかかったサイクル数 (分布) |
| `readLatency` | 要求から応答までの tick (分布) |
| `deadlineOnTime::IME` / `::FME` | 締め切りまでに返った要求数 |
| `deadlineLate::IME` / `::FME` | 締め切りの後に返った要求数 |
| `slotsOverBudget` | 締め切りの後に終わったスロット数 |

### 置換ポリシ

| ポリシ | 使う値 | 追い出すライン |
|---|---|---|
| `LRURP` | 最後に触った時刻 | 最も古い |
| `MeMinRP` (最適置換) | `min_next_acc` | 次のアクセスが最も遠い (同点は古い方)。**論理順を基準にしたセット内 Belady、バイパスなし** |
| `MeMotionRP` (提案手法) | `mv_pred_next_slot` と、触ったスロット | 次の表のスコアが最も大きい (同点は古い方) |

`MeMotionRP` のスコア (現在のスロットは `player.currentSlot()`):

| ラインの状態 | スコア |
|---|---|
| 直前のスロットまでに触った | 0 (最も近い扱い) |
| 予測なし / 予測したスロットを過ぎた | 最大 |
| それ以外 | d = 予測スロット − 現在のスロット |

| パラメータ (`MeMotionRP`) | 既定 | 意味 |
|---|---|---|
| `player` | (必須) | 現在のスロットを返すプレイヤー |

### 注意: 最適置換の基準の順番
- プレイヤーは IME と FME から 1 サイクルに 1 件ずつ出すので、キャッシュには **スロット内で IME と FME が交互に** 届く
- そのため `gen_gem5_trace` は既定 (`--order interleave`) で、スロット内の IME と FME を 1 件ずつ交互に並べ、
  この並びを論理順として `seq` と `min_next_acc` を計算する
- 「IME を全部 → FME を全部」の並び (`--order stage`) で作ったトレースで最適置換を並列に走らせると、
  すぐ後に FME が読むラインを「遠い」と見なして追い出し、**LRU より悪くなる** (s210・768KiB で DRAM 読み出しが LRU の約 2 倍)
- 交互の並びでも、実際の到着順とは完全には一致しない (レイテンシで前後する) ので、最適置換は「論理順を基準にしたセット内 Belady」と定義する
- `MeMotionRP` は要求の拡張 (`MeAccessExtension`) から予測を読む。拡張のない要求は「予測なし」として扱う

## 5. テスト

```bash
python3 -m unittest discover -s configs/vvc_me/tests -v
```

- トレースの読み書き、プレイヤーの要求数・スロット数・締め切り判定・異常入力、DRAM の行ヒット
- LRU / 最適置換 / 提案手法のミス数が、テスト内の参照モデルと一致すること (ランダムなトレース、逐次)、および DRRIP の動作
