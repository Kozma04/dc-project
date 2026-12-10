#!/usr/bin/env python3
"""
Run plan for the experiment matrix, in randomized order with a FIXED order seed.

    python scripts/matrix_plan.py --study core       # 10/50/100 publishers x QoS 0/1 x steady/bursty
    python scripts/matrix_plan.py --study tls        # 50/100 publishers x QoS 1 x steady x TLS off/on
    python scripts/matrix_plan.py --study sweep      # extension C: 50 publishers, QoS 1, steady,
                                                     #   loss 0/1/3 % x delay 5/30 ms (jitter 5 ms)
    python scripts/matrix_plan.py --study adaptive   # extension B: 50 publishers, QoS 1, steady,
                                                     #   power-meter dead-band 0/2/5/10/20 W
Every condition is run once per seed (default 101 202 303 404 505).

Prints CSV: order,study,n,qos,load,seed,tls,delay,jitter,loss,deadband
The same arguments always give the same order (random.Random(order seed).shuffle).
"""
import argparse
import random

parser = argparse.ArgumentParser()
parser.add_argument("--study", choices=["core", "tls", "sweep", "adaptive"], required=True)
parser.add_argument("--seeds", type=int, nargs="+", default=[101, 202, 303, 404, 505])
parser.add_argument("--order-seed", type=int, default=909)
args = parser.parse_args()

DEFAULT_NETEM = ("20ms", "5ms", "1%")
runs = []
if args.study == "core":
    for n in (10, 50, 100):
        for qos in (0, 1):
            for load in ("steady", "bursty"):
                for seed in args.seeds:
                    runs.append(("core", n, qos, load, seed, 0) + DEFAULT_NETEM + (0,))
elif args.study == "tls":
    for n in (50, 100):
        for tls in (0, 1):
            for seed in args.seeds:
                runs.append(("tls", n, 1, "steady", seed, tls) + DEFAULT_NETEM + (0,))
elif args.study == "sweep":
    for loss in ("0%", "1%", "3%"):
        for delay in ("5ms", "30ms"):
            for seed in args.seeds:
                runs.append(("sweep", 50, 1, "steady", seed, 0, delay, "5ms", loss, 0))
else:
    for deadband in (0, 2, 5, 10, 20):
        for seed in args.seeds:
            runs.append(("adaptive", 50, 1, "steady", seed, 0) + DEFAULT_NETEM + (deadband,))

random.Random(args.order_seed).shuffle(runs)

print("order,study,n,qos,load,seed,tls,delay,jitter,loss,deadband")
for index, run in enumerate(runs, start=1):
    print(",".join(str(x) for x in (index,) + run))
