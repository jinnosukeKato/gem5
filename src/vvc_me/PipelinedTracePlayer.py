from m5.objects.ClockedObject import ClockedObject
from m5.params import *
from m5.proxy import *

class PipelinedTracePlayer(ClockedObject):
    type = "PipelinedTracePlayer"
    cxx_header = "vvc_me/pipelined_trace_player.hh"
    cxx_class = "gem5::PipelinedTracePlayer"

    port = RequestPort("Port to the reference frame cache")
    system = Param.System(Parent.any, "System this player belongs to")
    trace_file = Param.String("Binary trace file")
    max_outstanding = VectorParam.Unsigned([16, 16], "Max outstanding requests per stage (IME, FME)")
    issue_width = VectorParam.Unsigned([1, 1], "Requests issued per cycle per state (IME, FME)")
    slot_cycles = Param.Cycles(
        0,
        "Real-time budget per pipeline slot. 0: no schedule (each slot starts when the previous one finishes); "
        ">0: slot k starts at max(k * slot_cycles, end of the previous slot); its deadline is start + slot_cycles",
    )
    truncate = Param.Bool(
        False,
        "With slot_cycles > 0: cut a slot off at its deadline and drop the requests not yet issued "
        "(the next slot starts on schedule). False: never drop; count requests answered after the deadline as late",
    )
