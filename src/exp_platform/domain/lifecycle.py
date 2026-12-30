from collections.abc import Mapping
from typing import Literal

from exp_platform.domain.assignment import State

Command = Literal["start", "pause", "stop"]


class Conflict(Exception):
    def __init__(self, reason: str, current_version: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.current_version = current_version


def transition(state: State, command: Command) -> tuple[State, str]:
    if command == "start" and state == "draft":
        return "running", "start"
    if command == "start" and state == "paused":
        return "running", "resume"
    if command == "pause" and state == "running":
        return "paused", "pause"
    if command == "stop" and state in ("running", "paused"):
        return "stopped", "stop"
    raise Conflict("invalid-transition")


def edit_action(state: State, traffic: int, patch: Mapping[str, object]) -> str:
    if state == "draft":
        return "edit"
    if state == "stopped":
        raise Conflict("invalid-transition")
    if set(patch) != {"traffic_bps"}:
        raise Conflict("frozen-configuration")
    proposed = patch["traffic_bps"]
    if type(proposed) is not int or proposed <= traffic:
        raise Conflict("traffic-not-increased")
    return "ramp"
