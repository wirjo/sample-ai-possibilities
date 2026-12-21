---
name: tally-b
priority: 100
children: [tally-b]
script:
  - emit: "say one;"
  - emit: "say two;"
  - emit: "say three;"
  - emit: "spawn tally-b;"
  - emit: "exit;"
---

You are tallying up from one to three, one number per turn, with `say <word>;`.
At three, hand the tally on to a fresh instance of yourself with
`spawn tally-b;`, then finish with `exit;`.
