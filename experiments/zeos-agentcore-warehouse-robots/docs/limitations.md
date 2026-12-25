# Limitations

## Scope

- **Simulated devices, one robot.** The Lambda function reports every allowed command as done.
  There is no motion, no actuator feedback beyond the one `status` line per call, and no fleet.
  The lidar event and the warehouse management system's updates come from a scripted
  `SimulatedFloor`: a person appears after the first allowed drive move, and the aisle is
  reported blocked after the first stop.
- **Supervisory, not real-time.** Every actuation is a network call to the Gateway. The
  `deadline: 50ms` on the lidar vector is recorded by ZEOS, not enforced. An emergency stop
  belongs on the robot, in a certified safety system.
- **Not safety-certified.** Nothing here has been assessed against ISO 10218, ISO 3691-4 or any
  other standard.
- **Synthetic attention masks.** ZEOS's protected mode masks attention inside a model it hosts.
  Claude on Amazon Bedrock is reached through an API, so the kernel enforces at the command
  boundary instead.
- **No action gates.** ZEOS has code for gating individual actions, but its documentation does not
  yet mark it as released, so this sample does not use it.

## Behaviour that differs from a production design

- **The safety handler does not wait for the aisle to clear.** It stops the drive and returns
  right away, and the planner resumes with the blocked aisle in its diff. In this ZEOS release, a
  handler that blocks on a read gives up the CPU, so the suspended planner would run again before
  the aisle cleared. A real robot would keep the drive interlocked locally until its own scanner
  reports the aisle clear.
- **The door rule covers every caller of this Gateway.** `no_door_open_from_missions` forbids
  `door___open` for every principal, which is right here because only missions call this
  Gateway. If people or other systems shared it, the policy would name the mission role as the
  principal, or check a session attribute.
- **ZEOS checks the pipe, not the arguments.** The planner may write any `drive move`; the speed
  cap lives in Cedar only. A speed that is not an integer is passed on as a string rather than
  the bridge guessing. Policy in AgentCore then fails closed: the speed comparison cannot be
  evaluated on a string ("Value does not match expected type"), and the call is denied.
- **Guardrail checks are probabilistic.** The same text can score differently on another day.
  The sample does not depend on the score of WO-2: if the guardrail accepted WO-1 too, the
  capability check and Cedar would still stop the door.
- **A guardrail outage was not tested.** A Cedar evaluation error at the Gateway was seen to
  deny the call. What Policy in AgentCore does when the Bedrock Guardrails call itself fails
  (throttled or unavailable) was not observed. Check it before relying on the guardrail
  policy to refuse work orders during an outage.
- **A refusal ends the mission.** If the model returns no command, the mission stops where it is
  and reports `stopped_early`. There is no retry or fallback model. See
  [observations.md](observations.md#model-refusals).

## Known warnings

`zeos lint case/warehouse` reports two `write-up-without-schema` warnings: the planner writes
the ring-2 `drive` and `arm` pipes at integrity 3, and those pipes have no schema. They are
sinks that no job reads, and every write becomes a Gateway call that the Cedar policies
evaluate.

## Later

Fleet supervision (one kernel, many robots), an edge kernel where losing the link suspends
missions, action gates once ZEOS releases them, and a ROS 2 or simulator adapter in place of
the simulated floor.
