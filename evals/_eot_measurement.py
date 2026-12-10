import statistics
from collections import defaultdict
from pathlib import Path

from evals._replay_cassette import SpeechMessage, read_cassette
from fakeyou.transcription.eot import EAGER_PAUSE_SECONDS, looks_complete

CASSETTES = Path("evals/fixtures/simulator/cassettes")


def _utterances(
    messages: list[SpeechMessage],
) -> list[tuple[float, float, list[tuple[float, str]], bool]]:
    utterances: list[tuple[float, float, list[tuple[float, str]], bool]] = []
    current: list[tuple[float, str]] = []
    started_at: float | None = None
    for message in sorted(messages, key=lambda item: item.offset):
        kind = message.message.get("type")
        at = message.offset
        if kind == "speechStart":
            current = []
            started_at = at
        elif kind == "transcript":
            text = str(message.message.get("transcript") or "").strip()
            if text:
                current.append((at, text))
        elif kind in ("speechEnd", "speechComplete") and started_at is not None:
            utterances.append((started_at, at, current, bool(current)))
            started_at = None
            current = []
    return utterances


def _eager_lead(interims: list[tuple[float, str]], final_at: float) -> tuple[float | None, bool]:
    fired_at: float | None = None
    false_eager = False
    for index, (at, text) in enumerate(interims):
        deadline = at + EAGER_PAUSE_SECONDS
        next_at = interims[index + 1][0] if index + 1 < len(interims) else final_at
        if deadline < next_at and looks_complete(text):
            if fired_at is None:
                fired_at = deadline
            elif text != interims[index - 1][1]:
                false_eager = True
    return (final_at - fired_at if fired_at is not None else None), false_eager


def main() -> None:
    leads: list[float] = []
    total = 0
    fired = 0
    false_positives = 0
    per_cassette: defaultdict[str, list[float]] = defaultdict(list)
    for path in sorted(CASSETTES.glob("*.jsonl")):
        messages = [line for line in read_cassette(path) if isinstance(line, SpeechMessage)]
        by_clip: defaultdict[tuple[str, int], list[SpeechMessage]] = defaultdict(list)
        for message in messages:
            by_clip[(message.clip, message.take)].append(message)
        for (_clip, _take), clip_messages in sorted(by_clip.items()):
            for _started, final_at, interims, spoke in _utterances(clip_messages):
                if not spoke or not interims:
                    continue
                total += 1
                lead, false_eager = _eager_lead(interims, final_at)
                if lead is not None:
                    fired += 1
                    leads.append(lead)
                    per_cassette[path.name].append(lead)
                if false_eager:
                    false_positives += 1
    leads.sort()
    print(f"utterances={total} eager_fired={fired} false_eagers={false_positives}")
    if leads:
        median = statistics.median(leads)
        p90 = leads[min(len(leads) - 1, round(0.9 * (len(leads) - 1)))]
        print(
            f"lead_ms median={round(median * 1000)} p90={round(p90 * 1000)}"
            f" min={round(leads[0] * 1000)} max={round(leads[-1] * 1000)}"
        )
    for name, values in sorted(per_cassette.items()):
        print(
            f"{name}: fired={len(values)} median_lead_ms={round(statistics.median(values) * 1000)}"
        )


if __name__ == "__main__":
    main()
