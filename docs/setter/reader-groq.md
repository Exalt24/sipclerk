# What a language model makes of replies the rules cannot read

Run 2027-01-02 with `scripts/setter_reader_check.py` on `openai/gpt-oss-20b on Groq`. 26 of 31 sentences were given a label a person would accept. Median 453 ms per sentence, longest 885 ms. The sentences were written to get past the rules, so this is not the share of a real call that the model reads correctly. An unclear or unusable answer leaves the sentence to the rules, which ask again.

| Question | Caller said | Model's label | Accepted |
|---|---|---|---|
| opening | Go on then, shoot. | yes | yes |
| opening | Fire away. | yes | yes |
| opening | I am just walking out the door. | bad_time | yes |
| opening | Who gave you permission to ring this line? Do not ever contact me. | do_not_call | yes |
| need | Our phone has gone very quiet lately. | answer | yes |
| need | We have got a lad who sorts all that for us. | have_someone | yes |
| need | Is there somebody I can actually chat with? | person | yes |
| budget | Honestly that is more than we could ever swing. | price | yes |
| budget | Not a single cent right now. | nothing | yes |
| budget | I would have to ask our bookkeeper. | unsure | yes |
| timeline | The sooner the better. | now | yes |
| timeline | Once the holidays are out of the way. | much_later | no, wanted within_months |
| timeline | When the second location opens, which is a long way off. | much_later | yes |
| decider | Buck stops here. | unclear | no, wanted yes |
| decider | The accountant gets a say in it as well. | unsure | no, wanted shared |
| decider | That call sits with head office. | shared | no, wanted no |
| offer | I will pass on that one. | no | yes |
| offer | Could you drop me a line so I can look it over? | send_info | yes |
| offer | We are skint. | price | yes |
| slot | Let us do the sooner of the two. | first | yes |
| slot | I am tied up both of those, sorry. | neither | yes |
| email_check | Spot on. | yes | yes |
| email_check | You have butchered it. | no | yes |
| existing | Something came up and I will not be able to make it at all. | cancel | yes |
| existing | Can we push it back a bit? | move | yes |
| existing | We are good for that one. | keep | yes |
| budget | Am I going to be locked in if I sign up with you? | Is there a long contract | yes |
| timeline | How soon would the phone actually start ringing? | How long does it take to see results or get the first leads | yes |
| offer | Are you lot actually over here in the States? | Where are you based | yes |
| offer | If we part ways, do the ads walk out with me? | Is there a long contract | no, wanted Who owns the ad account |
| offer | What is the weather doing over there? | unclear | yes |

A rule already had an answer for these, rightly or wrongly, so the model was not asked (it cannot correct a rule): "Wednesday week is out, make it the one before." (slot question); "Would a sparky like me be your sort of customer?" (need question).
