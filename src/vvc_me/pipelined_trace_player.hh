#ifndef __VVC_ME_PIPELINED_TRACE_PLAYER_HH__
#define __VVC_ME_PIPELINED_TRACE_PLAYER_HH__

#include <cstdint>
#include <deque>
#include <fstream>
#include <memory>
#include <string>
#include <vector>

#include "base/statistics.hh"
#include "mem/packet.hh"
#include "mem/port.hh"
#include "mem/request.hh"
#include "params/PipelinedTracePlayer.hh"
#include "sim/clocked_object.hh"
#include "sim/eventq.hh"
#include "vvc_me/me_access_ext.hh"

namespace gem5
{

/**
 * パイプライン化された動き探索 (IME / FME) の参照読み出しを再生する。
 *
 * - トレースを スロット単位で読み込み、ステージごとのキューに積む
 * - 各サイクル、ステージごとに 発行数 (issue_width) と 未完了数 (max_outstanding) の
 *   上限の範囲で 64B の読み出し要求を出す
 * - そのスロットの要求が全部返ってきたら次のスロットへ進む (バリア)
 *
 * slot_cycles > 0 のときは、実時間の日程で動かす (締め切りミス率を測る):
 * - スロット k は「最初のスロットの開始 + k × slot_cycles」より前には始めない。
 *   それより遅れていれば、前のスロットが終わり次第すぐ始める
 * - スロットの締め切り = 実際の開始 + slot_cycles (遅れは次のスロットの締め切りに持ち越さない)
 * - truncate = false (既定): 打ち切らない。スロットの要求は全部出し、締め切りの後に返った要求を late と数える
 *   (要求の流れがポリシによらず同じになる)
 * - truncate = true: 締め切りでスロットを打ち切り、まだ出していない要求は捨てる (dropped)。
 *   次のスロットは日程どおりに始める
 * - 要求は 締め切りまでに返った (onTime) / 遅れて返った (late) / 打ち切られた (dropped) に分けて数える
 */
class PipelinedTracePlayer : public ClockedObject
{
  public:
    /** トレースの stage の値 (VTM のログのステージ番号と同じ) */
    enum Stage : uint8_t { IME = 1, FME = 2 };
    /** ステージ数。キューやパラメータの配列は IME から順に並べる */
    static constexpr unsigned NUM_STAGES = FME - IME + 1;
    /** ステージ番号 → 配列の添字 (IME → 0, FME → 1) */
    static constexpr unsigned
    stageIndex(uint8_t stage)
    {
        return stage - IME;
    }

  private:
    /** キャッシュ側へつながるポート (要求を出す側) */
    class PlayerPort : public RequestPort
    {
      public:
        PlayerPort(const std::string &name, PipelinedTracePlayer &owner)
            : RequestPort(name), owner(owner)
        {}

      protected:
        bool recvTimingResp(PacketPtr pkt) override;
        void recvReqRetry() override;

      private:
        PipelinedTracePlayer &owner;
    };

    /**
     * パケットに積んで往復させる送り手側の情報。
     * レスポンスが返ってきたときに、どのステージの要求か・いつ出したかを知るため。
     */
    struct PlayerSenderState : public Packet::SenderState
    {
        PlayerSenderState(uint8_t stage, Tick issued, uint32_t slot,
                          Tick deadline)
            : stage(stage), issued(issued), slot(slot), deadline(deadline)
        {}
        uint8_t stage;
        Tick issued;
        uint32_t slot;  // 要求を出したスロット
        Tick deadline;  // そのスロットの締め切り (日程なしなら MaxTick)
    };

    // --- 処理 ---
    void tick();
    bool readRecord(TraceFormat &rec);
    bool loadNextSlot();
    void startNextSlot();
    void endSlot();
    void slotDeadlinePassed();
    void finishIfDone();
    PacketPtr makePacket(const TraceFormat &rec);
    void handleResponse(PacketPtr pkt);
    void handleRetry();
    bool hasPendingWork() const;
    bool slotFinished() const;
    void scheduleTick();

    // --- 構成 ---
    PlayerPort port;
    const RequestorID requestorId;
    const std::string traceFile;
    const std::vector<unsigned> maxOutstanding; // ステージごと
    const std::vector<unsigned> issueWidth;     // ステージごと (1 サイクルあたり)
    const Cycles slotCycles;                    // 1 スロットの実時間の予算 (0 なら日程なし)
    const bool truncate;                        // 締め切りでスロットを打ち切るか

    // --- 状態 ---
    std::ifstream trace;
    std::vector<std::deque<TraceFormat>> queues; // 現在のスロットの未発行の要求
    std::vector<unsigned> outstanding;           // ステージごとの未完了数
    TraceFormat lookahead{};  // 読み込んだ次のスロットの先頭レコード
    bool haveLookahead = false;
    uint32_t curSlot = 0;
    Tick slotStart = 0;
    Tick slotDeadline = MaxTick;   // いまのスロットの締め切り
    Tick scheduleBase = 0;         // 日程の原点 (最初のスロットの開始)
    uint32_t firstSlot = 0;        // トレースの最初のスロット番号
    bool slotActive = false;       // いまのスロットの要求を出している最中か
    bool traceDone = false;        // 全スロットを処理し終えた (遅れた応答を待つだけ)
    unsigned curSlotOutstanding = 0; // いまのスロットで出して未完了の要求の数
    PacketPtr retryPkt = nullptr; // 送信を断られて再送待ちのパケット

    EventFunctionWrapper tickEvent;
    EventFunctionWrapper slotStartEvent;    // 日程どおりに次のスロットを始める
    EventFunctionWrapper slotDeadlineEvent;  // スロットの締め切り (打ち切り)

    // --- 統計 ---
    struct PlayerStats : public statistics::Group
    {
        PlayerStats(statistics::Group *parent);
        statistics::Vector requests;       // ステージごとの要求数
        statistics::Scalar slots;          // 処理したスロット数
        statistics::Histogram slotCycles;  // 1 スロットにかかったサイクル数
        statistics::Histogram readLatency; // 要求を出してから返るまで [tick]
        // 締め切り (slot_cycles > 0 のときだけ意味がある。日程なしなら全部 onTime)
        statistics::Vector deadlineOnTime;  // 締め切りまでに返った要求
        statistics::Vector deadlineLate;    // 締め切りの後に返った要求
        statistics::Vector deadlineDropped; // 締め切りまでに出せず打ち切った要求
        statistics::Scalar slotsTruncated;  // 締め切りで打ち切ったスロット (truncate のとき)
        statistics::Scalar slotsOverBudget; // 締め切りの後に終わったスロット (打ち切らないとき)
    } stats;

  public:
    PARAMS(PipelinedTracePlayer);
    PipelinedTracePlayer(const Params &p);

    Port &getPort(const std::string &if_name,
                  PortID idx = InvalidPortID) override;
    void startup() override;

    /**
     * いま処理しているパイプラインのスロット。
     * 置換ポリシ (MeMotionRP) が「現在の時刻」として使う (getVictim には時刻が渡されないため)
     */
    uint32_t currentSlot() const { return curSlot; }
};

} // namespace gem5

#endif // __VVC_ME_PIPELINED_TRACE_PLAYER_HH__
