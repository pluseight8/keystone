#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Finite-state confirmation model. Run directly; no third-party dependencies."""

from collections import deque
from dataclasses import dataclass, replace
import json


@dataclass(frozen=True)
class State:
    # Ticks represent send opportunities at 0, 800 and 1600 ms, proof expiry
    # at 2400 ms and retirement at 3000 ms. No common clock on the wire.
    tick: int = 0
    initiator: str = "old"
    responder: str = "old"
    pending: bool = True
    sent: int = 0
    received: int = 0


def transitions(state, retire):
    """The adversary can withhold, reorder or replay any emitted record."""
    if state.tick < 4:
        tick = state.tick + 1
        initiator = state.initiator
        if retire and tick == 4 and initiator == "old":
            initiator = "off"
        yield "clock", replace(state, tick=tick, pending=state.pending and tick < 3,
                               initiator=initiator)
    if state.pending:
        yield "cancel", replace(state, pending=False)
        bit = 1 << state.tick
        if not state.sent & bit:
            yield f"issue-{state.tick}", replace(state, sent=state.sent | bit)
    for index in range(3):
        bit = 1 << index
        if state.sent & bit and not state.received & bit:
            # One successful open for each independent AEAD counter. All other
            # deliveries of this record stutter; its echo becomes available.
            yield f"deliver-{index}", replace(state, received=state.received | bit,
                                              responder="new")
        if state.pending and state.received & bit:
            yield f"echo-{index}", replace(state, initiator="new", pending=False)


def reachable(start, successors):
    paths = {start: ()}
    pending = deque([start])
    while pending:
        state = pending.popleft()
        for event, after in successors(state):
            if after not in paths:
                paths[after] = (*paths[state], event)
                pending.append(after)
    return paths


def confirmation(retire):
    # The initial transition ends just before the first send. The initiator
    # has already fenced old keys and verified a pinned peer's signed offer
    # response with fresh keys satisfying its stored minimum capabilities.
    paths = reachable(State(), lambda state: transitions(state, retire))
    split = []
    for state, path in paths.items():
        assert not state.received & ~state.sent
        assert state.initiator != "new" or state.responder == "new"
        assert not state.pending or state.tick < 3
        if state.tick == 4 and {state.initiator, state.responder} == {"old", "new"}:
            split.append(path)
    # Force one lost echo; allow the second request and only its echo.
    events = ("issue-0", "deliver-0", "clock", "issue-1", "deliver-1", "echo-1")
    state = State()
    for event in events:
        state = dict(transitions(state, retire))[event]
    assert state.initiator == state.responder == "new"
    assert any(s.initiator == "off" and s.responder == "new" for s in paths) == retire
    assert bool(split) != retire
    return {"reachable_states": len(paths), "terminal_live_split_states": len(split),
            "counterexample": list(min(split, key=len)) if split else None}


@dataclass(frozen=True)
class Candidates:
    active: str = "baseline"
    # Two independent signed inbound offers for the same peer each took a
    # snapshot of the original session. Their proofs can arrive in any order.
    remaining: tuple = ("a", "b")
    first_install: str = ""


def promotions(state, compare):
    for candidate in state.remaining:
        remaining = tuple(c for c in state.remaining if c != candidate)
        if compare and state.active != "baseline":
            yield "reject-" + candidate, replace(state, remaining=remaining)
        else:
            yield "install-" + candidate, Candidates(candidate, remaining,
                                                     state.first_install or candidate)


def stale_proof(compare):
    states = reachable(Candidates(), lambda s: promotions(s, compare))
    wrong = [path for s, path in states.items() if s.first_install and s.active != s.first_install]
    assert bool(wrong) != compare
    assert any(s.active == "a" for s in states) and any(s.active == "b" for s in states)
    return {"reachable_states": len(states), "stale_overwrites": len(wrong)}


@dataclass(frozen=True)
class Crossed:
    # Both authenticated offers are outstanding before either is delivered.
    outbound: tuple = (0, 1)
    offers: tuple = (0, 1)
    accepted: tuple = ()


def arbitrate(state, tie_break):
    for sender in state.offers:
        receiver = 1 - sender
        offers = tuple(peer for peer in state.offers if peer != sender)
        if tie_break and receiver in state.outbound and receiver < sender:
            yield f"decline-{sender}", replace(state, offers=offers)
        else:
            outbound = tuple(peer for peer in state.outbound if peer != receiver)
            accepted = tuple(sorted((*state.accepted, sender)))
            yield f"accept-{sender}", Crossed(outbound, offers, accepted)


def crossed(tie_break):
    states = reachable(Crossed(), lambda s: arbitrate(s, tie_break))
    terminal = [state for state in states if not state.offers]
    if tie_break:
        assert all(s.outbound == (0,) and s.accepted == (0,) for s in terminal)
    no_initiator = sum(not s.outbound for s in terminal)
    assert bool(no_initiator) != tie_break
    return {"reachable_states": len(states), "no_surviving_initiator": no_initiator}


if __name__ == "__main__":
    print(json.dumps({"fenced": confirmation(True), "unfenced_control": confirmation(False),
                      "baseline_check": stale_proof(True), "unchecked_control": stale_proof(False),
                      "crossed": crossed(True), "no_tie_break_control": crossed(False)},
                     indent=2))
