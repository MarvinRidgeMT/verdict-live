# Verdict Live • Complete the redesign

Work in the existing Verdict repository. Inspect the running product at [Verdict Live](https://verdict-live-six.vercel.app/), read the repository’s instructions, identify the real data and entry points, then implement the frontend and verify it. Keep unrelated edits intact. Leave deployment to the owner.

## The brief

Someone arriving for the first time should understand an outage, follow the decision and check the evidence without knowing Kubernetes. An experienced engineer should be able to skip directly to the diff or the original run. Make both feel like the same product.

The owner selected the dark titanium, amber light, ivory typography and fine orbital lines in Art/01_Opening.png, Art/02_Incident_Library.png and Art/03_Ask_Verdict.png. Art/04_Mobile.png shows the phone composition. Match these references across every screen. They take priority over any older direction. Use the eleven numbered images in Frames to find the content for the other states. Watch Verdict_Full_Walkthrough.mp4 for timing and inspect Verdict_Preview.html for the interaction flow if available. The HTML is a local design prototype with canned responses, a rendered cart sequence and short summaries. Keep all existing product features, data paths and integrations in production. The public recordings and current source files decide all factual conflicts.

## Design system

- Start with near-black #07080B. Add a soft blue steel light from the upper right and one low amber reflection. Avoid bright page flashes between sections. Keep text on a clean, high-contrast area. Use ivory #FAF7EF for primary actions and text, muted silver #C0C4CC for supporting lines, and amber #FFAE52 for active selections. Use mint #81F3C8 only for an independently verified recovery. Pair every state with words.
- Use DM Sans or an equivalent grotesk. Set one short, meaningful phrase per large heading in a contrasting high-contrast italic such as Bodoni Moda. DM Mono is for incident numbers, labels, code, timestamps and metrics. Use upright figures in tables. Avoid wrapping the value and unit onto separate lines.
- On wide screens the masthead occupies about 10% of the viewport height. Align the wordmark and hero copy near the same 5–6% left inset. Position the main object near 70% of the viewport width. Give it enough space to cast a soft shadow. Keep a clear route to Incidents, How it works, Results, Setup and Ask Verdict. Deep links and browser Back must preserve the selected run and time where possible.
- One physical idea carries the whole product. The service is a softly beveled stack of brushed titanium with a warm glass layer. Its etched V stays small. A fine orbital arc passes behind it and returns in front. One point of light may move during a transition. Hold the settled frame still. The object is a visual metaphor for software. Never imply that the hardware failed.
- Follow the change in scale of [EDOLUS](https://edolus.com/) and the continuity of [Podium](https://podium.global/). Create original geometry and motion. Use fresh, selectable HTML for every control and line of copy. Never use a flat screenshot as a working page.

## Sequence and behavior

| Film | Screen | Implementation |
|---|---|---|
| 0–3 s | Landing | Start on “The cart is down.” Identify Verdict as an AI on-call engineer. Show Play incident and Explore all 7. Label the recording. Wait for the visitor to start it. |
| 3–7 s | Diagnosis | Lift the lid. The central glass tile catches the light as the 24 MiB limit appears. Link that setting to the actual supporting evidence. |
| 7–10 s | Safety | Approach the glass from the same angle. Show the proposed 24 MiB to 256 MiB change for this specific practice case. Separate the safety decision, approval, application and health check. |
| 10–16 s | Verification | Return to the wide view. Only after verification may the seam change to mint. Show the 120-second healthy interval for this practice run. For other outcomes, show the recorded handoff, block or rollback with its reason. |
| 16–21 s | Evidence | Keep the dark background. Set the changed lines beside the six recorded events. Allow inspecting the raw log, service map, time, source and cost. An event should seek to its point in the replay. Returning should preserve progress. |
| 21–26 s | Incidents | Seven keyboard-selectable rows. The chosen scenario changes the object and caption. Two independent slabs represent the two-fault example. The first five are practice cases. The two end-to-end captures are also recordings. |
| 26–31 s | How it works | Move the model to the left and expand it into four layers. Selecting Notice, Investigate, Decide or Check highlights the corresponding layer. Use one open explanation at a time. Provide the routing, human review and rollback details on demand. |
| 31–37 s | Results | Pair both systems on the same scale for each metric. Show 29 unseen failure types. The inspected comparison showed 74% vs 97% correct diagnosis, 17% vs 52% verified fixes, 0% vs 7% false fix claims and $0.050 vs $0.089 per incident. Use the live evaluation data. Include both runs, methodology, definitions and the harness correction. |
| 37–43 s | Setup | Keep the commands in a single readable terminal with copy feedback. Explain the second terminal and prerequisites. Preserve the existing cluster, Git, alerts, approval example and review instructions. Provide separate copy actions when commands require different terminals. |
| 43–51.5 s | Ask Verdict | Turn the orbit into a small luminous filament sphere over one centered composer. Show useful example questions. On submit, keep the question visible and provide a concise supported answer with a link to the relevant evidence. Preserve the real helper’s supported scope. Include empty, loading, error and unsupported-question states. |

## Motion and accessibility

The movie is a guided preview. Keep real navigation user controlled. Preserve normal scroll and provide pause, seek, restart, speed, next event, previous event and skip-to-outcome actions. Derive UI from one selected scenario and timestamp. Seeking backward should remove downstream evidence. Changing incidents must cancel stale camera moves, queued callbacks and requests. Never replay a successful ending for an unresolved incident.

Use a persistent 3D scene when the stack supports it. Render a stable first frame before loading heavy assets. Separate the lid, board, glass and base transforms. Animate with acceleration and deceleration, then settle. Aim for 700–1000 ms per deliberate camera move, 250–400 ms to open details and 120–180 ms for small controls. Direct seeks should resolve immediately. Stop drawing when the scene is offscreen. Use no autoplay audio or scroll lock.

At phone widths place the model above the copy, collapse the navigation, give the main action full usable width and keep the playback controls reachable. Preserve the evidence view as a sheet or a separate route. Show the mobile accordion’s expanded row with a minus symbol and aria-expanded=true. Keep touch targets at least 44 px where possible. Support keyboard operation, visible focus, Escape, focus return, reduced motion and an accessible text version of the replay. When 3D is unavailable, use static compositions for each step.

## Finish and verify

Implement the full flow. Check all seven recordings through completion. Test fast switching, pause/resume, failed verification, handoff, rollback, keyboard navigation, cold loads, disabled WebGL, long log lines, reduced motion and narrow phones. Check 390, 768, 1280 and 1440 px widths. Compare captures with the reference at actual size, refine the most visible mismatches, and rerun the existing build and tests. Return a concise report with screenshots, a short recording, working features, skipped tests and remaining issues. Never claim a test you could not run.
