#!/usr/bin/env python3
"""
Run plan for the experiment matrix, in randomized order with a FIXED order seed.

    python scripts/matrix_plan.py --study core            # 3 scales x 2 QoS x 2 loads x seeds
    python scripts/matrix_plan.py --study tls             # scales 50,100 x QoS 1 x steady x TLS off/on x seeds
    python scripts/matrix_plan.py --study core --seeds 101 202 303 404 505

Prints CSV: order,study,n,qos,load,seed,tls
The same arguments always give the same order (random.Random(order seed).shuffle).
"""
import argparse
import random

parser = argparse.ArgumentParser()
parser.add_argument("--study", choices=["core", "tls"], required=True)
parser.add_argument("--seeds", type=int, nargs="+", default=[101, 202, 303, 404, 505])
parser.add_argument("--order-seed", type=int, default=909)
args = parser.parse_args()

runs = []
if args.study == "core":
    for n in (10, 50, 100):
        for qos in (0, 1):
            for load in ("steady", "bursty"):
                for seed in args.seeds:
                    runs.append(("core", n, qos, load, seed, 0))
else:
    for n in (50, 100):
        for tls in (0, 1):
            for seed in args.seeds:
                runs.append(("tls", n, 1, "steady", seed, tls))

random.Random(args.order_seed).shuffle(runs)

print("order,study,n,qos,load,seed,tls")
for index, run in enumerate(runs, start=1):
    print(",".join(str(x) for x in (index,) + run))
