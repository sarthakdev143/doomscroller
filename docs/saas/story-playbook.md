# Story playbook: how Zack D. Films tells a Short

Status: December 2026, branch `team/blender-motion`. Distilled from the six Zack D. Films Shorts already measured in
`motion-reference.md` (their Whisper transcripts and shot strips; no new downloads). `app/motion/story.py` puts these
rules in its writer prompt (`_RULES`) and its self-review, so every story3d script is written and scored against them.

## The six transcripts, by structure

| Short | Hook (first words) | Gap | Escalation | Twist | Payoff |
|---|---|---|---|---|---|
| Morgue light | "She rolled the last body into the cooler, then reached for the light switch" | "but her co-workers stopped her" | they leave, the lights stay on | "the person they placed in there was a little six-year-old boy" | "the lights stayed on until it was time for him to finally go home" |
| Dog upright | "The dog was hit by a car, and although he survived" | "he started doing something strange" | wheelchair fails, a few steps, stronger | "eventually he was just standing upright" | "Now he walks around on two legs, almost like a human" |
| Kidnapping | "The men burst into their home" | she watched them drag her husband away | police, helicopter, two days | "there had never been a kidnapping" | "just so he could go drinking with his friends" |
| Salad towers | "Pizza Hut only allowed one trip to the salad bar, so they would..." | how do you cheat one bowl | dressing walls, carrots, two feet tall | the restaurant paid for it | "some say these food towers were to blame" |
| Jam choice | "One table sold 24 kinds of jam, while the other sold only six" | which sold more | tasting, 3% vs 30% | fewer choices sold ten times more | "made the choice much easier" |
| Thanos | "When Thanos snaps, half the universe dies" | why would anyone | resources, collapse, his logic | "the fear behind it isn't crazy" | a question to the viewer (the one essay-style Short) |

## The rules

1. **Hook = the strange true event, first.** Third person, past tense, one concrete person (or animal), mid-action:
   "The dog was hit by a car", "The men burst into their home". Never a date, a name card, a summary, "Did you know",
   "Imagine" or a question. The YouTube title carries the question; the narration answers it as a story.
2. **Curiosity gap.** The hook withholds the why. Line 2 adds one odd detail ("but her co-workers stopped her",
   "so he started doing something strange") that makes the viewer need the end.
3. **Escalation: 3-5 beats of cause and effect**, chained by "but", "so", "then", "until", "eventually". Each beat
   raises the stakes or the strangeness. A story, never a list. One plain line may explain the mechanism ("You see,
   with 24 options customers second-guessed themselves").
4. **Twist or reveal at ~80%**: the fact that makes everything before it read differently ("a little six-year-old
   boy", "there had never been a kidnapping").
5. **Payoff line**: short, quiet, ironic or warm; it closes the gap. No call to action, no "comment below" (5 of 6).
6. **Pace: 2.4-3.1 words a second (median 2.7)**: 88-100 words for 32-36 s; 8-18 words a line, joined by commas.
7. **Tone**: calm, confident, intrigued; drama by understatement; plain everyday words; numbers as people say them;
   no exclamation marks, no hype words ("insane", "crazy" only as a quoted thought).
8. **Every line is filmable**: concrete verbs (rolled, reached, grabbed, dragged, pushed himself upright) in a
   concrete place. That is what lets every picture be literal.
9. **The picture follows the words**: a new picture only when the words bring a new action, place, person, reaction
   or reveal; the camera keeps moving inside each picture (see `motion-reference.md`, "How it feels").
10. **Delivery**: a calm adult male narrator; the voice starts on frame 0; a breath of silence before the twist;
    punctuation is delivery (commas where he breathes, "..." only before the twist).

## Comment triggers: why people type under a Zack Short

The owner's verdict on the first two story3d Shorts (December 2026): "decent", but nobody would comment. Zack's Shorts
get thousands of comments because each one plants something to react to. From the six transcripts:

| Trigger | What it is | In the references |
|---|---|---|
| **Irony** | a true detail that is ironic, absurd or darkly funny, said deadpan, never explained as a joke | the kidnapping was staged "just so he could go drinking with his friends" |
| **Wait, what?** | the twist makes a viewer rewind or type "wait what" | "there had never been a kidnapping"; "the person they placed in there was a little six-year-old boy" |
| **Argument** | a relatable or debatable angle: who was to blame, would you have done it, the unfairness | Thanos: "the fear behind it isn't crazy"; the salad towers that "some say" closed the bar |
| **Punchline payoff** | the last line lands like the end of a joke: short, dry, surprising, it reframes the story | "Now he walks around on two legs, almost like a human" |

Rules 11-14 for the writer (in `story._RULES`): at least one ironic or darkly funny true detail; a twist strong
enough for "wait, what?"; an implied debate or tag-a-friend angle, never asked as a question to the viewer; a payoff
that lands as a punchline. Still no call to action.

**Best of five.** `story.write` drafts five scripts in parallel, one angle each (open on the most absurd detail,
start where it went wrong, build to an ironic punchline, lead with the unbelievable detail, a darkly funny twist of
fate). One review call scores every draft from 1 to 10 on hook, irony, comment bait, twist, payoff and picture,
keeps the best and rewrites it once when any of its scores is under 8. The fact-check runs last on the winner.

## The second style: Problem -> Fix -> Perfect setup (Blueprintoon)

Read from the public channel page only (December 2026): Blueprintoon (@blueprintoon), 41.9K subscribers from a
handful of Shorts: "NEVER touch your corn snake when its eyes go blue" (3.5M views), "Ranking Best Sleeper Builds"
(4.7M), "Never Keep Koi in a Tank (Do This Instead)" (122K), "Your cockatiel is NOT playing with its mirror" (56K).
Its line: "Every setup fails first. Then we fix it. Animated shorts that build the perfect pet & home setup, one
problem at a time." It links every product shown (an affiliate site) and asks for setup requests in the comments.

| Beat | What it does | Example ("NEVER put your goldfish in a bowl") |
|---|---|---|
| **Warning hook** | "NEVER ...", "Your X is NOT ...", "Do this instead": the viewer may own this setup now | "NEVER put your goldfish in a round bowl. Do this instead." |
| **The wrong setup fails** | 2 lines, visible on screen, with the plain reason | murky bowl, the fish gasping at the surface: no filter, little oxygen |
| **The fix, step by step** | 3-4 lines, one real item each and why; each built on screen (drops in, snaps into place) | tank, filter, gravel, plants |
| **The perfect setup** | the finished build and how the animal is better off | "Now your goldfish swims in clean water, with room to grow" |
| **Comment trigger** | one easy question (the style's only question) | "What would you add to your tank first?" |

**Its viral rubric** (`story._RUBRIC["setup"]`), 1-10 each, the best of five drafts rewritten once when any is
under 8: hook (a warning that makes an owner think "wait, I do that"), failure (the wrong setup fails visibly and
believably), build (each step one clear item with its reason, satisfying to watch), payoff (the finished setup is a
clear, satisfying upgrade), comment_bait (an easy question viewers will answer), picture (every shot shows its words,
the setup growing step by step). Pace and plain words as above; only established care facts; no brand names (the
affiliate links are a publishing step, not narration).

**Its scene plan**: places with a table (room, kitchen, bedroom); `"subject": "setup"` shots frame the setup from
above its table; a step's shot has `"build": true` and its new items appear one by one, 0.7 s apart (dropping 25 cm
while scaling up, eased in and out: no pop); a built setup stays for later lines in the same place; a person may
react or point in 1-2 shots. Setup items so far: fish bowl (murky), aquarium, gravel, water plants, filter, goldfish.

## How the product follows it

- `story.write(topic)`: five calls write drafts with their shot plans from the catalogs only (cast kinds, places,
  motion-capture actions, expressions, props, camera moves); one call scores them on the viral rubric above, keeps
  the best and rewrites it once when weak; the last call is the existing fact-check (`review.check`), whose sure
  fixes change the words and keep the shot plan.
- `story.direct(lines, topic, catalog)`: one call directs a narration the owner already approved (no word changed)
  from a renderer's catalog: film3d's by default, or the 2.5D cartoon's (`cartoon/short.CATALOG`: its sets, actions,
  props, cast). It adds a scene's `year`, a shot's own `place` and its `strike` word (lightning or a blow lands on it).
- `story.storyboard(script, catalog)`: before anything is drawn, one call writes a visual gag for every phrase
  (`story.phrases`: each sentence, split at a comma only where both sides keep three words): what the viewer sees,
  the key action, the camera, the payoff frame, and its 1-3 shots from the catalog (actions, ECU focus, gags such as
  speed lines, impact frames, slow motion). A second call scores each phrase on whether it reads with the sound off
  and rewrites those under 8. `cartoon/short.py` renders the storyboard; its vision critic scores three frames of
  every shot against the storyboard (under 8, or unjudged, fails).
- `story.clean` maps every name outside a catalog to its synonym or closest real entry, or drops it, and lists each
  substitution in the script's `plan_report`; `film3d.check` refuses a prop with no asset; Blender (`scene.py`) raises
  when a person has no clip for an action or a prop's asset is missing, so a beat never silently shows less.
- Voice: Orpheus 3B `orpheus_dan` (US male, the most pitch movement at Zack's pace in the December 2026
  bake-off, motion-blender.md) on the render GPU, Kokoro `am_michael` without one; 0.45 s more silence before a
  `reveal` line (`pipeline.timeline`).
