#include "vvc_me/me_replacement_policies.hh"

#include <cassert>
#include <limits>

#include "base/logging.hh"
#include "mem/packet.hh"
#include "params/MeMotionRP.hh"
#include "params/MeMinRP.hh"
#include "sim/cur_tick.hh"
#include "vvc_me/pipelined_trace_player.hh"

namespace gem5
{

namespace replacement_policy
{

namespace
{
/** パケットに付いたトレースのレコード (なければ nullptr) */
const TraceFormat *
recordOf(const PacketPtr pkt)
{
    if (!pkt || !pkt->req) {
        return nullptr;
    }
    auto ext = pkt->req->getExtension<MeAccessExtension>();
    return ext ? &ext->record : nullptr;
}
} // anonymous namespace

// ---------------------------------------------------------------------------
// MeMin
// ---------------------------------------------------------------------------
MeMin::MeMin(const Params &p) : Base(p) {}

void
MeMin::invalidate(const std::shared_ptr<ReplacementData>& replacement_data)
{
    auto d = std::static_pointer_cast<MeMinReplData>(replacement_data);
    d->valid = false;
    d->nextAcc = ME_NO_NEXT;
    d->lastTouchTick = 0;
}

void
MeMin::update(const std::shared_ptr<ReplacementData>& replacement_data,
              const PacketPtr pkt) const
{
    auto d = std::static_pointer_cast<MeMinReplData>(replacement_data);
    const TraceFormat *rec = recordOf(pkt);
    d->valid = true;
    d->nextAcc = rec ? rec->min_next_acc : ME_NO_NEXT;
    d->lastTouchTick = curTick();
}

void
MeMin::touch(const std::shared_ptr<ReplacementData>& replacement_data,
             const PacketPtr pkt)
{
    update(replacement_data, pkt);
}

void
MeMin::touch(const std::shared_ptr<ReplacementData>& replacement_data) const
{
    update(replacement_data, nullptr);
}

void
MeMin::reset(const std::shared_ptr<ReplacementData>& replacement_data,
             const PacketPtr pkt)
{
    update(replacement_data, pkt);
}

void
MeMin::reset(const std::shared_ptr<ReplacementData>& replacement_data) const
{
    update(replacement_data, nullptr);
}

ReplaceableEntry*
MeMin::getVictim(const ReplacementCandidates& candidates) const
{
    assert(candidates.size() > 0);
    ReplaceableEntry *victim = nullptr;
    const MeMinReplData *best = nullptr;
    for (const auto &c : candidates) {
        auto d = std::static_pointer_cast<MeMinReplData>(c->replacementData);
        if (!d->valid) {
            return c; // 空きのウェイを最優先
        }
        if (!best || d->nextAcc > best->nextAcc ||
            (d->nextAcc == best->nextAcc &&
             d->lastTouchTick < best->lastTouchTick)) {
            best = d.get();
            victim = c;
        }
    }
    return victim;
}

std::shared_ptr<ReplacementData>
MeMin::instantiateEntry()
{
    return std::make_shared<MeMinReplData>();
}

// ---------------------------------------------------------------------------
// MeMotion
// ---------------------------------------------------------------------------
MeMotion::MeMotion(const Params &p)
    : Base(p),
      player(p.player),
      protectRecent(p.protect_recent)
{
    fatal_if(!player, "MeMotionRP needs player (PipelinedTracePlayer)");
}

uint32_t
MeMotion::now() const
{
    return player->currentSlot();
}

uint64_t
MeMotion::score(const MeMotionReplData &d, uint32_t cur) const
{
    const uint64_t worst = std::numeric_limits<uint64_t>::max();
    if (protectRecent && uint64_t(d.lastSlot) + 1 >= cur) {
        return 0; // 直前のスロットまでに触ったライン
    }
    if (d.predSlot == ME_NO_PRED || d.predSlot < cur) {
        return worst; // 予測なし / 予測したスロットを過ぎた
    }
    return d.predSlot - cur;
}

void
MeMotion::invalidate(const std::shared_ptr<ReplacementData>& replacement_data)
{
    auto d = std::static_pointer_cast<MeMotionReplData>(replacement_data);
    d->valid = false;
    d->predSlot = ME_NO_PRED;
    d->lastSlot = 0;
    d->lastTouchTick = 0;
}

void
MeMotion::update(const std::shared_ptr<ReplacementData>& replacement_data,
                 const PacketPtr pkt) const
{
    auto d = std::static_pointer_cast<MeMotionReplData>(replacement_data);
    const TraceFormat *rec = recordOf(pkt);
    d->valid = true;
    d->predSlot = rec ? rec->mv_pred_next_slot : ME_NO_PRED;
    d->lastSlot = now();
    d->lastTouchTick = curTick();
}

void
MeMotion::touch(const std::shared_ptr<ReplacementData>& replacement_data,
                const PacketPtr pkt)
{
    update(replacement_data, pkt);
}

void
MeMotion::touch(const std::shared_ptr<ReplacementData>& replacement_data) const
{
    update(replacement_data, nullptr);
}

void
MeMotion::reset(const std::shared_ptr<ReplacementData>& replacement_data,
                const PacketPtr pkt)
{
    update(replacement_data, pkt);
}

void
MeMotion::reset(const std::shared_ptr<ReplacementData>& replacement_data) const
{
    update(replacement_data, nullptr);
}

ReplaceableEntry*
MeMotion::getVictim(const ReplacementCandidates& candidates) const
{
    assert(candidates.size() > 0);
    const uint32_t cur = now();
    ReplaceableEntry *victim = nullptr;
    uint64_t bestScore = 0;
    Tick bestTick = 0;
    for (const auto &c : candidates) {
        auto d = std::static_pointer_cast<MeMotionReplData>(c->replacementData);
        if (!d->valid) {
            return c; // 空きのウェイを最優先
        }
        const uint64_t s = score(*d, cur);
        if (!victim || s > bestScore ||
            (s == bestScore && d->lastTouchTick < bestTick)) {
            victim = c;
            bestScore = s;
            bestTick = d->lastTouchTick;
        }
    }
    return victim;
}

std::shared_ptr<ReplacementData>
MeMotion::instantiateEntry()
{
    return std::make_shared<MeMotionReplData>();
}

} // namespace replacement_policy
} // namespace gem5
