import asyncio
import hashlib
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from cloakbrowser.human.actionability import ActionabilityError
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from fakeyou.meet.meet import (
    DEFAULT_MEET_SIGNALS,
    CallObservation,
    MeetSignals,
    observe_call_state,
)

WatchdogEventKind = Literal[
    "manual_action_required",
    "manual_action_cleared",
    "manual_action_expired",
    "modal_dismissed",
    "modal_observed",
    "watchdog_failed",
]

DIALOG_SELECTOR = '[role="dialog"], [role="alertdialog"], dialog[open]'
OBSERVATION_TIMEOUT_SECONDS = 5.0
MODAL_ACTION_TIMEOUT_SECONDS = 6.0
MODAL_ACTIONS_BUDGET_SECONDS = 8.0
_PEOPLE_COUNT = re.compile(r"People\s*[-–:]\s*(\d+)\s+participants?", re.IGNORECASE)
_DIALOG_XPATH = '(//*[@role="dialog" or @role="alertdialog"] | //dialog[@open])'
_SNAPSHOT_ROLE = re.compile(r"^\s*-\s+([a-z]+)")
_INPUT_ROLES = frozenset(
    {
        "textbox",
        "searchbox",
        "combobox",
        "listbox",
        "checkbox",
        "radio",
        "switch",
        "slider",
        "spinbutton",
        "tab",
        "option",
        "treeitem",
        "menuitemcheckbox",
        "menuitemradio",
    }
)


@dataclass(frozen=True, slots=True)
class WatchdogEvent:
    kind: WatchdogEventKind
    fingerprint: str
    detail: str
    ttl_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class WatchdogCheck:
    observation: CallObservation
    events: tuple[WatchdogEvent, ...]
    next_check_seconds: float
    participant_count: int | None = None
    observation_failed: bool = False


@dataclass(frozen=True, slots=True)
class _Modal:
    index: int
    text: str
    fingerprint: str
    buttons: int
    inputs: int

    @property
    def notice(self) -> bool:
        return self.inputs == 0 and self.buttons <= 1

    @property
    def category(self) -> str:
        return "notice" if self.notice else "unrecognised"


async def _read_modals(page: Page) -> list[_Modal]:
    dialogs = page.locator(DIALOG_SELECTOR)
    result: list[_Modal] = []
    seen: set[str] = set()
    for index in range(min(await dialogs.count(), 32)):
        dialog = dialogs.nth(index)
        if not await dialog.is_visible():
            continue
        raw = await dialog.evaluate("el => el.innerText.slice(0, 4000)", timeout=2000)
        snapshot = await dialog.aria_snapshot(timeout=2000)
        if not isinstance(raw, str) or not isinstance(snapshot, str):
            raise TypeError("Dialog text and structure must be strings")
        roles = [
            match.group(1) for match in map(_SNAPSHOT_ROLE.match, snapshot.splitlines()) if match
        ]
        fingerprint = hashlib.sha256("\n".join(roles).encode()).hexdigest()
        if fingerprint not in seen:
            result.append(
                _Modal(
                    index,
                    " ".join(raw.split()),
                    fingerprint,
                    buttons=roles.count("button"),
                    inputs=sum(role in _INPUT_ROLES for role in roles),
                )
            )
            seen.add(fingerprint)
    return result


def _dialog_buttons(index: int) -> str:
    return (
        f"xpath={_DIALOG_XPATH}[{index + 1}]//*[(self::button or @role='button') and "
        "not(ancestor-or-self::*[@aria-hidden='true' or @hidden])]"
    )


async def _click_visible_button(page: Page, index: int) -> None:
    buttons = page.locator(_dialog_buttons(index))
    for position in range(await buttons.count()):
        button = buttons.nth(position)
        if await button.is_visible():
            await button.click(timeout=2000)
            return


async def _current(page: Page, fingerprint: str) -> _Modal | None:
    return next(
        (item for item in await _read_modals(page) if item.fingerprint == fingerprint), None
    )


async def close_modal(page: Page, modal: _Modal) -> bool:
    try:
        current = await _current(page, modal.fingerprint)
        if current is None:
            return True
        target = page.locator(DIALOG_SELECTOR).nth(current.index)
        await target.press("Escape", timeout=2000)
        current = await _current(page, modal.fingerprint)
        if current is None:
            return True
        if current.notice and current.buttons == 1:
            await _click_visible_button(page, current.index)
            return await _current(page, modal.fingerprint) is None
    except (PlaywrightError, ActionabilityError, TypeError):
        return False
    return False


async def dismiss_notices(page: Page) -> tuple[str, ...]:
    dismissed: list[str] = []
    for modal in reversed(await _read_modals(page)):
        if modal.notice and await close_modal(page, modal):
            dismissed.append(modal.category)
    return tuple(dismissed)


@dataclass(frozen=True, slots=True)
class _ObservedUI:
    observation: CallObservation
    modals: list[_Modal]
    events: list[WatchdogEvent]
    now: float
    participant_count: int | None


class UIWatchdog:
    def __init__(
        self,
        page: Page,
        *,
        signals: MeetSignals = DEFAULT_MEET_SIGNALS,
        observe: Callable[[Page, MeetSignals], Awaitable[CallObservation]] = observe_call_state,
        monotonic: Callable[[], float] = time.monotonic,
        manual_action_ttl_seconds: float = 180.0,
    ) -> None:
        if manual_action_ttl_seconds <= 0:
            raise ValueError("manual_action_ttl_seconds must be positive")
        self._page = page
        self._signals = signals
        self._observe = observe
        self._monotonic = monotonic
        self._ttl = manual_action_ttl_seconds
        self._quiet_checks = 0
        self._lobby_detail: str | None = None
        self._lobby_checks = 0
        self._handled: set[str] = set()
        self._manual: dict[str, float] = {}
        self._expired: set[str] = set()
        self._lock = asyncio.Lock()
        self._stable: dict[str, int] = {}
        self._last_observation = CallObservation("unknown", "UI has not been observed")

    async def check(self) -> WatchdogCheck:
        async with self._lock:
            try:
                async with asyncio.timeout(OBSERVATION_TIMEOUT_SECONDS):
                    observed = await self._observe_ui()
            except TimeoutError:
                self._quiet_checks = 0
                return WatchdogCheck(
                    self._last_observation,
                    (WatchdogEvent("watchdog_failed", "", "TimeoutError"),),
                    5.0,
                    observation_failed=True,
                )
            if isinstance(observed, WatchdogCheck):
                return observed
            return await self._act_on_modals(observed)

    async def _attempt_modal(
        self, modal: _Modal, observed: _ObservedUI, events: list[WatchdogEvent]
    ) -> None:
        try:
            async with asyncio.timeout(MODAL_ACTION_TIMEOUT_SECONDS):
                await self._handle_modal(modal, observed.observation, observed.now, events)
        except TimeoutError:
            self._unconfirmed(modal, events)

    def _unconfirmed(self, modal: _Modal, events: list[WatchdogEvent]) -> None:
        self._handled.add(modal.fingerprint)
        events.append(WatchdogEvent("modal_observed", modal.fingerprint, modal.category))

    def _sweep_expired(self, now: float, events: list[WatchdogEvent]) -> None:
        for fingerprint, deadline in self._manual.items():
            if now >= deadline and fingerprint not in self._expired:
                self._expired.add(fingerprint)
                events.append(
                    WatchdogEvent(
                        "manual_action_expired", fingerprint, "Manual action deadline expired"
                    )
                )

    def _sweep_cleared(self, visible: set[str], events: list[WatchdogEvent]) -> None:
        for fingerprint in self._manual.keys() - visible:
            del self._manual[fingerprint]
            self._expired.discard(fingerprint)
            events.append(
                WatchdogEvent(
                    "manual_action_cleared", fingerprint, "The blocking dialog is no longer visible"
                )
            )

    async def _handle_modal(
        self,
        modal: _Modal,
        observation: CallObservation,
        now: float,
        events: list[WatchdogEvent],
    ) -> None:
        fingerprint = modal.fingerprint
        if self._stable[fingerprint] < 2 or fingerprint in self._manual:
            return
        if modal.inputs and observation.state not in ("in_call", "unknown"):
            self._manual[fingerprint] = now + self._ttl
            events.append(
                WatchdogEvent("manual_action_required", fingerprint, modal.category, self._ttl)
            )
            return
        if fingerprint in self._handled:
            return
        closed = not modal.inputs and await close_modal(self._page, modal)
        self._handled.add(fingerprint)
        events.append(
            WatchdogEvent(
                "modal_dismissed" if closed else "modal_observed", fingerprint, modal.category
            )
        )

    async def _observe_ui(self) -> _ObservedUI | WatchdogCheck:
        events: list[WatchdogEvent] = []
        now = self._monotonic()
        self._sweep_expired(now, events)
        try:
            observation = await self._observe(self._page, self._signals)
        except PlaywrightError as error:
            self._quiet_checks = 0
            self._lobby_detail = None
            self._lobby_checks = 0
            events.append(WatchdogEvent("watchdog_failed", "", type(error).__name__))
            return WatchdogCheck(
                CallObservation("unknown", "UI observation failed"),
                tuple(events),
                5.0,
                observation_failed=True,
            )
        observation = self._debounce_lobby(observation)
        self._last_observation = observation
        try:
            modals = await _read_modals(self._page)
        except (PlaywrightError, TypeError) as error:
            self._quiet_checks = 0
            self._stable.clear()
            events.append(WatchdogEvent("watchdog_failed", "", type(error).__name__))
            return WatchdogCheck(observation, tuple(events), 5.0)
        visible = {modal.fingerprint for modal in modals}
        self._stable = {
            fingerprint: self._stable.get(fingerprint, 0) + 1 for fingerprint in visible
        }
        self._sweep_cleared(visible, events)
        self._handled.intersection_update(visible)
        count = await read_participant_count(self._page) if observation.state == "in_call" else None
        return _ObservedUI(observation, modals, events, now, count)

    async def _act_on_modals(self, observed: _ObservedUI) -> WatchdogCheck:
        events = observed.events
        attempting: _Modal | None = None
        try:
            async with asyncio.timeout(MODAL_ACTIONS_BUDGET_SECONDS):
                for modal in observed.modals:
                    attempting = modal
                    await self._attempt_modal(modal, observed, events)
                    attempting = None
        except TimeoutError:
            if attempting is not None:
                self._unconfirmed(attempting, events)
        self._quiet_checks = 0 if observed.modals else self._quiet_checks + 1
        delay = 20.0 if self._quiet_checks >= 3 else 5.0
        return WatchdogCheck(observed.observation, tuple(events), delay, observed.participant_count)

    def _debounce_lobby(self, observation: CallObservation) -> CallObservation:
        if observation.state != "lobby":
            self._lobby_detail = None
            self._lobby_checks = 0
            return observation
        if observation.detail == self._lobby_detail:
            self._lobby_checks += 1
        else:
            self._lobby_detail = observation.detail
            self._lobby_checks = 1
        if self._lobby_checks < 2:
            return CallObservation("unknown", "Waiting to confirm the lobby observation")
        return observation


async def read_participant_count(page: Page) -> int | None:
    try:
        labels = await page.get_by_role("button").evaluate_all(
            """buttons => buttons.slice(0, 256).filter(el => {
                const rect = el.getBoundingClientRect();
                const style = getComputedStyle(el);
                return rect.width > 0 && rect.height > 0
                    && style.visibility !== 'hidden' && style.display !== 'none';
            }).map(el => (el.getAttribute('aria-label') || '').slice(0, 200))"""
        )
    except PlaywrightError:
        return None
    if not isinstance(labels, list):
        return None
    counts: set[int] = set()
    for label in labels:
        if isinstance(label, str) and (match := _PEOPLE_COUNT.fullmatch(label.strip())):
            counts.add(int(match.group(1)))
    if len(counts) != 1:
        return None
    count = counts.pop()
    return count if count > 0 else None
