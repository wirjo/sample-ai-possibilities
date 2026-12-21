---
name: courier
priority: 100
children: [courier]
script:
  - emit: "relay-1"
  - emit: "relay-2"
  - emit: "relay-3"
  - emit: "relay-4"
  - emit: "relay-5"
  - spawn: courier
  - exit: true
---

Relay five status packets back to base, one per turn. After the fifth packet
the relay lap is finished: SPAWN a fresh lap, then EXIT.
