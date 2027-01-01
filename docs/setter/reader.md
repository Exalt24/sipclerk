# What the local model makes of replies the rules cannot read

Run 2027-01-02 with `scripts/setter_reader_check.py` on `qwen3.5:4b` under Ollama, on one desktop GPU. 21 of 26 sentences were given a label a person would accept. Median 131 ms per sentence, longest 161 ms. The sentences were written to get past the rules, so this is not the share of a real call that the model reads correctly. An unclear or unusable answer leaves the sentence to the rules, which ask again.

| Question | Caller said | Model's label | Accepted |
|---|---|---|---|
| opening | Go on then, shoot. | yes | yes |
| opening | Fire away. | yes | yes |
| opening | I am just walking out the door. | bad_time | yes |
| opening | Who gave you permission to ring this line? Do not ever contact me. | do_not_call | yes |
| need | Our phone has gone very quiet lately. | unclear | no, wanted answer |
| need | We have got a lad who sorts all that for us. | have_someone | yes |
| need | Is there somebody I can actually chat with? | person | yes |
| budget | Honestly that is more than we could ever swing. | price | yes |
| budget | Not a single cent right now. | nothing | yes |
| budget | I would have to ask our bookkeeper. | unclear | no, wanted unsure |
| timeline | The sooner the better. | now | yes |
| timeline | Once the holidays are out of the way. | within_months | yes |
| timeline | When the second location opens, which is a long way off. | much_later | yes |
| decider | Buck stops here. | shared | no, wanted yes |
| decider | The accountant gets a say in it as well. | shared | yes |
| decider | That call sits with head office. | have_someone | no, wanted no |
| offer | I will pass on that one. | not_interested | yes |
| offer | Could you drop me a line so I can look it over? | send_info | yes |
| offer | We are skint. | price | yes |
| slot | Let us do the sooner of the two. | first | yes |
| slot | I am tied up both of those, sorry. | neither | yes |
| email_check | Spot on. | yes | yes |
| email_check | You have butchered it. | unclear | no, wanted no |
| existing | Something came up and I will not be able to make it at all. | cancel | yes |
| existing | Can we push it back a bit? | move | yes |
| existing | We are good for that one. | keep | yes |

A rule already had an answer for these, rightly or wrongly, so the model was not asked (it cannot correct a rule): "Wednesday week is out, make it the one before." (slot question).
