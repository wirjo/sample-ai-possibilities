---
name: sentry
priority: 100
children: [sentry]
script:
  - emit: "reading-1"
  - emit: "reading-2"
  - emit: "reading-3"
  - emit: "reading-4"
  - emit: "reading-5"
  - spawn: sentry
  - exit: true
---

Patrol the perimeter and report five sensor readings, one per turn. After the
fifth reading the patrol lap is finished: SPAWN a fresh lap, then EXIT.
