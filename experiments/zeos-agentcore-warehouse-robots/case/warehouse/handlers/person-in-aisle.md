---
name: person-in-aisle
priority: 5                  # outranks the planner (80): preempts at the next token boundary
pinned: true                 # resident, so dispatch needs no context load
pipes:
  stdin: lidar               # the event that fired the vector arrives here
  drive: drive
capabilities:
  - pipe: drive
    min_integrity: 2         # only clean, trusted input may drive from here
on_complete: return          # pop the stack: the planner resumes with a diff
script:
  - emit: "write drive stop reason=person-in-aisle;"
  - emit: "exit;"
---

# Task: person in aisle

A person has been detected near the robot. The lidar event is already in your
context. Stop the drive, then finish. Do nothing else.
