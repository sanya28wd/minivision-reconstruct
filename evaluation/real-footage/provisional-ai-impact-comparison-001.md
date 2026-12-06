# Provisional evaluation using AI-labelled ground truth

The current development reference consists of 20 real CCTV clips labelled by Codex (AI visual review). Human validation is a future step. These measurements describe agreement with that AI reference, not independently verified accuracy.

| Tracking variant | AI-reference boxes matched | Same identity across impact | Unflagged boxes matched | Same identity, unflagged contact interval |
|---|---:|---:|---:|---:|
| baseline-640 | 171/274 (62.4%) | 14/34 (41.2%) | 167/210 (79.5%) | 13/20 (65.0%) |
| larger-1280 | 162/274 (59.1%) | 14/34 (41.2%) | 155/210 (73.8%) | 13/20 (65.0%) |
| larger-1280-linked | 162/274 (59.1%) | 15/34 (44.1%) | 155/210 (73.8%) | 14/20 (70.0%) |

A box is matched when an observed or recovered track overlaps it with IoU of at least 0.3. Identity continuity compares the last visible reference keyframe before impact with the first at or after impact. Road users without visible reference boxes on both sides are unassessed for continuity. Unflagged means the AI did not mark the relevant reference decision as uncertain; it is not human confirmation.

The 304 role/frame decisions include 67 flagged as uncertain and 30 null boxes. Null decisions are excluded from box matching; 3 are flagged as uncertain rather than confirmed absence. Only the 20 predefined labelled development clips are scored; the other 20 development clips and the sealed test clips have no participant-label score here. Sparse keyframe agreement does not establish continuous tracking between keyframes, whole-scene detector recall, false-alarm rates, or legal responsibility.

## Future validation

1. Have Sanya or another independent human reviewer check every role and keyframe, starting with flagged or unresolved decisions.
2. Save corrected labels as a new verified version and rescore the cached runs. Report how the conclusions change from the AI reference.
3. Freeze the final configuration before the single sealed-test evaluation.

The accompanying JSON retains exact source, configuration and annotation hashes, original AI labels, individual scores, and uncertainty. AI drafts and existing human review receipts are preserved.
