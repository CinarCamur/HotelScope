"""Deterministic, in-process fixtures. Guest text never selects behavior."""

import asyncio
from dataclasses import dataclass

from app.models.enums import AnalysisLayer

from .analysis_contracts import Refusal, Request


def decisions(code="MAINTENANCE", confidence="0.95", signal="SINGLE", probability="0.1",
              severity="0.65"):
    return dict(choice=dict(code=code, confidence=confidence),
                predicate=dict(signal=signal, score=probability), score=severity)


def reasoning(*issues, outcome="ISSUES", uncertain=False):
    return dict(outcome=outcome, issues=[dict(i) for i in issues], translation_uncertain=uncertain)


LINEN = dict(topic="LINEN", department="HOUSEKEEPING", severity="MEDIUM",
             category="LINEN_TOWELS", complaint_type="OPERATIONAL")
AC = dict(topic="AC", department="MAINTENANCE", severity="HIGH",
          category="AIR_CONDITIONING", complaint_type="IMPROVEMENT")
LEAK = dict(topic="LEAK", department="MAINTENANCE", severity="CRITICAL")


@dataclass(frozen=True)
class MockProvider:
    scenario: str
    delay_seconds: float = 0
    fault_step: int = 1

    async def analyze(self, request: Request) -> dict:
        first = request.layer == AnalysisLayer.DECISIONS_API
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if self.fault_step == (1 if first else 2):
            match self.scenario:
                case "timeout":
                    raise TimeoutError()
                case "failure":
                    raise ConnectionError()
                case "refusal":
                    raise Refusal()
                case "malformed":
                    return {"unexpected": True}
                case "unknown":
                    if first:
                        return decisions("UNKNOWN_TEAM")
                    return reasoning(dict(topic="GENERAL", department="UNKNOWN_TEAM", severity="LOW"))
        if first:
            match self.scenario:
                case "positive":
                    return decisions("NO_COMPLAINT", severity=None)
                case "single" | "delayed":
                    return decisions()
                case "mixed":
                    return decisions("OTHER")
                case "ambiguous":
                    return decisions(signal="AMBIGUOUS", probability="0.5")
                case "conflict":
                    return decisions(probability="0.95")
                case "low":
                    return decisions(confidence="0.6")
                case "multiple" | "duplicate" | "reordered" | "multilingual" | "translation":
                    return decisions("MULTIPLE_ISSUES", signal="MULTIPLE", probability="0.99")
                case _ if self.fault_step == 2:
                    return decisions("OTHER")
                case _:
                    raise ValueError("Unknown mock scenario")
        match self.scenario:
            case "ambiguous" | "conflict":
                return reasoning(outcome="UNCERTAIN")
            case "duplicate":
                return reasoning(AC, AC)
            case "reordered":
                return reasoning(AC, LINEN)
            case "mixed" | "low":
                return reasoning(LEAK)
            case _:
                return reasoning(LINEN, AC, uncertain=self.scenario == "translation")
