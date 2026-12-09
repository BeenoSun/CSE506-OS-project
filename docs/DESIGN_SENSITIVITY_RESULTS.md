# Scheduler mechanism ablation and parameter sensitivity

The 48-trial assignment is prepared. At this checkpoint, no timed trial has started, and there are no measured effects for the signal, budget or slice comparisons.

Each of three randomized blocks contains six moderate- and ten high-contention configurations. Five agents replay the frozen Follow-up 09 trajectories on two workload CPUs with four workers. The default-policy decision sequence matched the archived implementation over 65,536 events. [Study design and validation](IMPLEMENTATION_DETAILS.md#follow-up-11--mechanism-ablation-and-parameter-sensitivity)

On the prepared laptop, these commands display the assignment, run or resume it and generate the measurements from the retained host receipts.

```sh
make -j2
python3 -I scripts/run_design_sensitivity.py --plan
pkexec --disable-internal-agent /usr/bin/python3 -I -B "$PWD/scripts/run_design_sensitivity.py" --run --uid "$(id -u)"
python3 scripts/report_design_sensitivity.py --from-host /var/lib/cse506-followup11
```
