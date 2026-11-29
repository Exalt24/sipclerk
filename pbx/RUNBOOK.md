# PBX troubleshooting runbook

One page per fault, in the order a support engineer checks: registration, signalling, media, dial plan. Every page was written after the fault was induced in the Docker lab (`python scripts/pbx_lab.py faults`), diagnosed from the capture and the PBX log, fixed, and re-tested. The evidence quoted is from `docs/test-runs/2026-11-29-pbx-faults.txt`, and the offline regression for each page is named at its end.

Common first steps, whatever the ticket says:

1. Ask what the user did and heard: does the phone show registered, does it ring, is there audio, which direction.
2. Look at the registration: `asterisk -rx "pjsip show contacts"` (status Avail, Unavail or NonQual, and the address the PBX stored).
3. Capture where the call enters and, behind NAT, where it leaves: `tcpdump -i any -U -n -w /cap/x.pcap udp` on the PBX, the router and the phone's host, then read it with `python -c "from pbxkit import pcap"` (`sip_messages`, `rtp_flows`) or any SIP-aware viewer.
4. Read the PBX log for the minute of the call: `docker exec <pbx> grep -E "WARNING|ERROR|NOTICE" /var/log/asterisk/full` and `/var/log/asterisk/security`.
5. Let `pbxkit.diagnose.diagnose(Evidence)` name the layer, then confirm by hand.

---

## 1. Registration fails with 401 (wrong secret)

**Symptom a user reports.** "Alice's phone shows registration failed since the password was changed."

**Layer.** SIP authentication.

**Evidence.** At the PBX the capture shows `REGISTER`, `401 Unauthorized`, a second `REGISTER` that now carries the digest response, and a second `401`. The log has `Failed to authenticate` for the call id, and the security log has a `ChallengeResponseFailed` event with `AccountID="1001"`.

**Cause.** The secret on the phone and the `password=` in the `[1001]` auth section of `pjsip.conf` differ, here by the last character.

**Fix.** Set the same secret on both sides (the phone is the one that was changed in a real ticket), then `asterisk -rx "pjsip reload"`. A 401 on the first request is normal: it is the challenge. Two in a row is the signal.

**Verify.** `pjsip show contacts` lists the contact with a status; the capture shows `401` then `200 OK`.

**Regression.** `tests/test_pbx_diagnose.py::test_faulty_evidence_is_diagnosed_to_the_right_layer[wrong_secret]` and `test_evidence_after_the_fix_is_healthy[wrong_secret]`. Live: `tests/test_pbx_live.py::test_fault_fails_diagnoses_to_its_layer_then_works_after_the_fix[wrong_secret]`. The review tool's PBX001 keeps a weak replacement secret from being the fix.

---

## 2. Registration fails with 403 (ACL)

**Symptom a user reports.** "Carol's phone cannot register at all and nothing changed on her side."

**Layer.** SIP access control.

**Evidence.** The first `REGISTER` is answered `403 Forbidden` with no 401 challenge before it. The log has `Incoming SIP message from 10.77.10.41:5073 did not pass ACL test` and `Rejecting '10.77.10.41' due to a failure to pass ACL`. The security log stays empty: the request never reaches authentication.

**Cause.** The `type=acl` section of `pjsip.conf` denies `0.0.0.0/0` and permits a network that no longer contains the phone.

**Fix.** Permit the phone's network in the ACL (or the endpoint's `acl=`), `pjsip reload`. Do not widen the ACL to `0.0.0.0/0` to make the ticket go away: the review tool's PBX004 treats a permit-all ACL as no ACL.

**Verify.** `REGISTER`, `401`, `REGISTER`, `200 OK`.

**Regression.** `test_faulty_evidence_is_diagnosed_to_the_right_layer[acl_block]`; the live test with the same id.

---

## 3. One-way audio from a phone behind NAT

**Symptom a user reports.** "Erin, in the branch office behind the router, can be heard by Carol but hears nothing."

**Layer.** NAT and media.

**Evidence.** The call is answered (`200 OK`, `ACK`). The capture on the PBX shows RTP arriving from the router address `10.77.10.100` and no RTP leaving for that phone. The INVITE's SDP names the private address `10.77.20.51` while the packets arrive from the router, and the log has `Cannot connect to 10.77.20.51: Invalid argument`. The capture on the phone's own host shows it sending its audio (202 packets in the lab run) and receiving none.

**Cause.** The endpoint behind NAT has `rtp_symmetric=no` and `force_rport=no`, so the PBX answers the address in the SDP (private, unroutable from the PBX) instead of the address the audio came from.

**Fix.** On every endpoint behind NAT set `rtp_symmetric=yes`, `force_rport=yes` and `rewrite_contact=yes`, and keep `direct_media=no`. Reload.

**Verify.** The PBX capture shows RTP in both directions for the phone's media port.

**Regression.** `test_faulty_evidence_is_diagnosed_to_the_right_layer[no_rtp_symmetric]`. The static review catches this one before any call is placed: `test_static_review_flags_the_faulty_configuration_and_passes_the_fixed_one[no_rtp_symmetric-PBX009]`.

---

## 4. Calls fail with 488 (codec mismatch)

**Symptom a user reports.** "Alice dials 1002 and gets a fast busy; the phone says 'not acceptable here'."

**Layer.** SDP and codecs.

**Evidence.** `INVITE` (offering payload types 0 PCMU and 101 telephone-event), `401`, authenticated `INVITE`, `100 Trying`, then `488 Not Acceptable Here`. No RTP at all. The callee's phone never rang.

**Cause.** The caller's endpoint allows only `g722` while the phone offers only G.711, so the offer and the allow list have no codec in common and Asterisk refuses the call.

**Fix.** Allow a codec both sides speak: `disallow=all`, `allow=ulaw,alaw` (add `g722` if the phones have it), reload. Check the trunk's list too: an endpoint that shares no codec with the trunk fails every outside call the same way.

**Verify.** The call connects with `200 OK` and RTP both ways.

**Regression.** `test_faulty_evidence_is_diagnosed_to_the_right_layer[codec_mismatch]`; statically, `test_static_review_flags_the_faulty_configuration_and_passes_the_fixed_one[codec_mismatch-PBX010]`.

---

## 5. No audio either way (firewall drops the media range)

**Symptom a user reports.** "Calls from the branch office connect and ring, then both sides hear silence."

**Layer.** Firewall and media.

**Evidence.** Signalling is complete. The phone's host capture shows it sending RTP. The capture on the NAT router shows that RTP entering and none leaving toward the PBX. The PBX capture shows no RTP from that phone and the PBX sends none to it (it never learned where the phone is). Only the media ports are affected: SIP on 5060 passes.

**Cause.** A `FORWARD` rule on the router drops UDP `10000:10099`, the range set by `rtpstart` and `rtpend` in `rtp.conf`.

**Fix.** Allow that range through every firewall between the phones and the PBX (`iptables -D FORWARD ...` here). Keep the range small and the same on both sides: a firewall that opens only 5060 is the usual cause.

**Verify.** RTP in both directions at the PBX and at the router.

**Regression.** `test_faulty_evidence_is_diagnosed_to_the_right_layer[rtp_firewall]`. This fault has no static signature: the configuration files are correct.

---

## 6. Outside calls go to the wrong route (dial plan pattern)

**Symptom a user reports.** "Alice dials 9 and a ten digit number and hears a recorded refusal instead of the call going out."

**Layer.** Dial plan.

**Evidence.** The call is answered by the PBX itself (`200 OK` with no INVITE to the carrier), the log shows `Executing [92025550123@from-internal:1] Playback("PJSIP/1001-...", "invalid")`, and no INVITE for `2025550123` appears on the trunk leg.

**Cause.** The outbound pattern is `_9NXXNXXXXX`, one X short, so a 9 plus ten digits matches nothing specific and falls to the wider `_9X.` refusal.

**Fix.** Use `_9NXXNXXXXXX` (nine, then ten digits), `dialplan reload`. Prove it with the same call, and with `PBX012` of the review tool, which asks which route the best match of a sample number takes.

**Verify.** The INVITE to the carrier carries `sip:2025550123@` and the company caller ID.

**Regression.** `test_faulty_evidence_is_diagnosed_to_the_right_layer[dialplan_pattern]`; statically `test_the_one_digit_short_pattern_sends_a_ten_digit_number_to_the_refusal` and `PBX012`.

---

## 7. Menu key presses ignored (DTMF inband against RFC 4733)

**Symptom a user reports.** "A caller presses 1 for sales and the menu waits, then connects them to the operator instead."

**Layer.** DTMF signalling.

**Evidence.** The trunk call is answered and the menu plays. The caller's RTP carries the digit as a dual tone (697 Hz and 1209 Hz) inside the G.711 audio and no telephone-event packets; the offer had no `telephone-event`. The log has no `DTMF begin` and shows `Executing [t@ivr:1]`, the timeout extension.

**Cause.** The trunk endpoint listens for RFC 4733 events (`dtmf_mode=rfc4733`) while the carrier sends the digit as a tone.

**Fix.** `dtmf_mode=auto` on the trunk endpoint (RFC 4733 when offered, tone detection when not), or `inband`, or ask the carrier to offer `telephone-event`. Reload.

**Verify.** The log shows the digit and the queue is entered. The baseline run `inbound call whose carrier sends the digit as a tone` proves the fix.

**Regression.** `test_faulty_evidence_is_diagnosed_to_the_right_layer[dtmf_inband]`; the generated tone detector is tested for all twelve digits in `tests/test_pbx_kit.py`.
