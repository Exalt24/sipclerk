"""The outbound dialer's guards, each broken on purpose: a named test must go red.

    python scripts/mutation_check.py --only <ids from this file>
"""
from __future__ import annotations

from mutants import M

POLICY, CONV, INTENTS, CRM, DIALER = (f"sipclerk/outbound/{n}.py" for n in ("policy", "conversation", "intents", "crm", "dialer"))
RC, BOARD, SWITCH, LEADS = ("sipclerk/outbound/ringcentral.py", "sipclerk/outbound/dashboard.py", "sipclerk/outbound/standin/carrier.py",
                            "sipclerk/outbound/leads.py")

T_POLICY = ["tests/test_outbound_policy.py"]
T_TALK = ["tests/test_outbound_conversation.py"]
T_DIALER = ["tests/test_outbound_dialer.py"]
T_ADAPT = ["tests/test_outbound_adapters.py"]
T_CARRIER = ["tests/test_outbound_carrier_property.py"]

OUTBOUND_MUTANTS = [
    M("out-dnc-guard", POLICY, 'if lead.phone in dnc:\n        return "on the do-not-call list"', 'if False:\n        return "on the do-not-call list"',
      "a suppressed number can be dialled", T_POLICY),
    M("out-status-guard", POLICY, "if lead.status not in OPEN_STATUSES:", "if False:", "a finished lead is dialled again", T_POLICY),
    M("out-hours-guard", POLICY, 'if not is_open(policy, now, lead_zones(policy, lead)):\n        return "outside calling hours"', 'if False:\n        return "outside calling hours"',
      "calls outside calling hours", T_POLICY),
    M("out-due-guard", POLICY, "if lead.next_attempt_at is not None and lead.next_attempt_at > now:", "if False:", "a retry goes out early", T_POLICY),
    M("out-attempts-guard", POLICY, "if lead.attempts >= policy.max_attempts:\n        return \"attempts used up\"",
      "if False:\n        return \"attempts used up\"", "no attempt limit at dial time", T_POLICY),
    M("out-exhaust", POLICY, "if lead.attempts >= policy.max_attempts:\n        return Decision(\"exhausted\"",
      "if False:\n        return Decision(\"exhausted\"", "retries forever", T_POLICY),
    M("out-dnc-wins", POLICY, 'if asked_not_to_call or disposition == "do_not_call":', 'if disposition == "do_not_call":',
      "a do-not-call heard during a callback is lost", T_POLICY),
    M("out-callback-hours", POLICY, "due = next_open(policy, max(wanted, now), lead_zones(policy, lead))", "due = max(wanted, now)", "a callback ignores calling hours", T_POLICY),
    M("out-attempt-counted", POLICY, "attempts=lead.attempts + 1", "attempts=lead.attempts", "an attempt is not counted", T_POLICY),
    M("out-restart", CRM, "UPDATE leads SET status='retry' WHERE status='calling'", "UPDATE leads SET status='new', attempts=0 WHERE status='calling'",
      "a crash resets the attempts", T_POLICY),
    M("out-upload-dnc", LEADS, "suppressed=phone in dnc", "suppressed=False", "an uploaded suppressed number is queued", T_POLICY),
    M("out-talk-dnc", CONV, 'if intents.asked_not_to_call(text) or intent.kind == "do_not_call":', "if False:",
      "a spoken do-not-call is ignored", T_TALK),
    M("out-talk-dnc-mark", CONV, 'return [MarkDoNotCall(), *self._finish("do_not_call", "removed")]',
      'return [*self._finish("do_not_call", "removed")]', "the suppression is not recorded during the call", T_TALK),
    M("out-dnc-phrase", INTENTS, 'r"\\bstop calling\\b",', "", "stop calling is not understood", T_TALK),
    M("out-after-done", CONV, "if self.state == DONE:\n            return []\n        intent", "if False:\n            return []\n        intent",
      "the agent keeps talking after the call was decided", T_TALK),
    M("out-line-recheck", DIALER, "if lead.phone in self.crm.dnc():  # the last check before the line rings", "if False:",
      "a number added while preparing is rung", T_DIALER),
    M("out-dial-guard", DIALER, 'if reason := why_not(self.policy, lead, self.crm.dnc(), now):', "if reason := None:",
      "a direct call skips the rules", T_DIALER),
    M("out-dnc-at-once", DIALER, 'self.crm.add_dnc(lead.phone, "asked not to be called", self.clock.now())\n            self.event',
      "self.event", "the number is written only after the call", T_DIALER),
    M("out-followup-once", CRM, "INSERT OR IGNORE INTO followups", "INSERT OR REPLACE INTO followups", "a redelivered webhook repeats a task", T_DIALER),
    M("out-origin", BOARD, "return origin is None or origin == f\"{request.scheme}://{request.host}\"", "return True",
      "another site can start the campaign", T_DIALER),
    M("out-penalty", RC, "self._blocked_until[group] = self.clock() + pause", "pass", "requests during a rate penalty", T_CARRIER),
    M("out-raw", "sipclerk/outbound/sheets.py", '{"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"}',
      '{"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"}', "a lead name runs as a formula", T_ADAPT),
    M("out-loopback", SWITCH, "if host not in LOOPBACK:", "if False:", "the stand-in carrier can call another machine", T_ADAPT),
]
