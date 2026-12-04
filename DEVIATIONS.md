# Deviations

Fixes to frozen files, and places where the run could not follow the plan's timeline.

## Pre-tag authenticated probe

`mossfr.cli doctor` ran once before the tag `prereg-v1`, because the credentials arrived after the claims file already existed. It sent `GET /v1/tasks/task_` + 32 zeros and `GET /v1/models` (no auth). Result: models 200, task probe 404. No claim `expect`, quote, gym answer, or prediction was changed after that probe. The studies start after the tag.
