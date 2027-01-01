# The Synthflow backend, one run

`scripts/synthflow_run.py` against a real HighLevel developer sandbox. The requests are made by the script in Synthflow's documented shape; no Synthflow account is involved.

- free times offered: 2027-01-04T09:00:00-06:00, 2027-01-04T09:30:00-06:00, 2027-01-04T10:00:00-06:00
- booked: {'booked': True, 'id': 'lVTAeTKmOCBrnG4xm3TO', 'start': '2027-01-04T10:00:00-06:00', 'provider': 'GoHighLevel'}
- post call with a wrong signature: 401; signed: filed True; sent again: already True
- the appointment read back from HighLevel: confirmed at 2027-01-04T10:00:00-06:00, then cancelled

The note read back from HighLevel:

    Appointment setter call (synthflow), 2027-01-01 16:51
    Outcome: booked
    Summary: Maria Lopez: booked, 2 turns, ended by agent_goodbye.
    Answers: monthly budget: 2000
    Appointment: 2027-01-04T10:00:00-06:00 on GoHighLevel
    Recording: none
    Transcript:
    Agent: I have a time tomorrow. Does that work?
    Caller: Yes, book it.
