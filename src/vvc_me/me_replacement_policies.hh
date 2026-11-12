#ifndef __VVC_ME_ME_REPLACEMENT_POLICIES_HH__
#define __VVC_ME_ME_REPLACEMENT_POLICIES_HH__

#include <cstdint>
#include <memory>

#include "base/types.hh"
#include "mem/cache/replacement_policies/base.hh"
#include "vvc_me/me_access_ext.hh"

namespace gem5
{

struct MeMinRPParams;
struct MeMotionRPParams;
class PipelinedTracePlayer;

namespace replacement_policy
{

/**
 * 最適置換 (論理順を基準にしたセット内 Belady, バイパスなし)。
 * トレースの min_next_acc (同じラインの次のアクセスの seq) が最も遠いラインを追い出す。
 * 次のアクセスがないライン同士は、最後に触ったのが古い方を追い出す。
 */
class MeMin : public Base
{
  protected:
    struct MeMinReplData : ReplacementData
    {
        bool valid = false;
        uint64_t nextAcc = ME_NO_NEXT;
        Tick lastTouchTick = 0;
    };

  public:
    typedef MeMinRPParams Params;
    MeMin(const Params &p);

    void invalidate(const std::shared_ptr<ReplacementData>& replacement_data)
        override;
    void touch(const std::shared_ptr<ReplacementData>& replacement_data,
        const PacketPtr pkt) override;
    void touch(const std::shared_ptr<ReplacementData>& replacement_data) const
        override;
    void reset(const std::shared_ptr<ReplacementData>& replacement_data,
        const PacketPtr pkt) override;
    void reset(const std::shared_ptr<ReplacementData>& replacement_data) const
        override;
    ReplaceableEntry* getVictim(const ReplacementCandidates& candidates) const
        override;
    std::shared_ptr<ReplacementData> instantiateEntry() override;

  private:
    void update(const std::shared_ptr<ReplacementData>& replacement_data,
        const PacketPtr pkt) const;
};

/**
 * 提案手法: 動きから予測した次の使用スロット (トレースの mv_pred_next_slot) で置換する。
 *
 * 追い出すときのスコア (大きいほど先に追い出す):
 *   - 直前のスロットまでに触ったライン (protect_recent): 0 (最も近い扱い。同じ CTU の FME や
 *     隣の CTU の再利用は予測の対象外のため)
 *   - 予測なし / 予測したスロットを過ぎた: 最大
 *   - それ以外: d = 予測スロット - 現在のスロット
 * 同じスコアなら、最後に触ったのが古い方を追い出す。
 * 現在のスロットは player (PipelinedTracePlayer) から取る。
 */
class MeMotion : public Base
{
  protected:
    struct MeMotionReplData : ReplacementData
    {
        bool valid = false;
        uint32_t predSlot = ME_NO_PRED;
        uint32_t lastSlot = 0;
        Tick lastTouchTick = 0;
    };

  public:
    typedef MeMotionRPParams Params;
    MeMotion(const Params &p);

    void invalidate(const std::shared_ptr<ReplacementData>& replacement_data)
        override;
    void touch(const std::shared_ptr<ReplacementData>& replacement_data,
        const PacketPtr pkt) override;
    void touch(const std::shared_ptr<ReplacementData>& replacement_data) const
        override;
    void reset(const std::shared_ptr<ReplacementData>& replacement_data,
        const PacketPtr pkt) override;
    void reset(const std::shared_ptr<ReplacementData>& replacement_data) const
        override;
    ReplaceableEntry* getVictim(const ReplacementCandidates& candidates) const
        override;
    std::shared_ptr<ReplacementData> instantiateEntry() override;

  private:
    void update(const std::shared_ptr<ReplacementData>& replacement_data,
        const PacketPtr pkt) const;
    uint32_t now() const;
    uint64_t score(const MeMotionReplData &d, uint32_t now) const;

    PipelinedTracePlayer *player;
    const bool protectRecent;
};

} // namespace replacement_policy
} // namespace gem5

#endif // __VVC_ME_ME_REPLACEMENT_POLICIES_HH__
