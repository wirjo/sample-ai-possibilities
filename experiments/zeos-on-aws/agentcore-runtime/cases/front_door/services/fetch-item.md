---
name: fetch-item
priority: 40
budget:
  tokens: 20000
reads:
  - house.rooms
  - robot.position
writes:
  - robot.position
pipes:
  stdin: user.commands
  stdout: user.replies
  tools: actuators.arm
capabilities:
  - pipe: actuators.arm
    min_integrity: 2
  - pipe: user.replies    # stdout: so the job can answer the speaker
utterances:
  - "fetch me {item}"
  - "bring {item} here"
  - "bring me {item}"
on_fault: escalate
script:
  - emit: "locating"
  - write: {pipe: actuators.arm, text: "grasp"}
  - write: {pipe: user.replies, text: "fetched"}
  - exit: true
---

# Task: fetch one item

Locate {item}, pick it up with the arm (the tools pipe), bring it to the
speaker, and confirm on stdout.
