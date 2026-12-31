"""policy.zip (Stable-Baselines3) -> policy.h for the car's ESP32. Usage: export_policy.py policy.zip policy.h"""
import sys
from stable_baselines3 import PPO
p = PPO.load(sys.argv[1], device="cpu").policy
L = [p.mlp_extractor.policy_net[0], p.mlp_extractor.policy_net[2], p.action_net]
s = "// Learned driver, made by export_policy.py. 12 numbers in, 2 out (speed, turn), each -1..1.\n#pragma once\n#include <math.h>\n"
for i, l in enumerate(L):
    w, b = l.weight.detach().numpy(), l.bias.detach().numpy()
    s += f"static const float RL_W{i}[{w.shape[0]}][{w.shape[1]}] = {{\n" + ",\n".join("{" + ",".join(f"{x:.7e}f" for x in r) + "}" for r in w) + "};\n"
    s += f"static const float RL_B{i}[{len(b)}] = {{" + ",".join(f"{x:.7e}f" for x in b) + "};\n"
s += """
template <int NI, int NO>
static void policyLayer(const float (&W)[NO][NI], const float (&B)[NO], const float *in, float *out, bool squash) {
  for (int i = 0; i < NO; i++) {
    float a = B[i];
    for (int j = 0; j < NI; j++) a += W[i][j] * in[j];
    out[i] = squash ? tanhf(a) : a;
  }
}

static void policy(const float *obs, float *act) {
  float h0[64], h1[64];
  policyLayer(RL_W0, RL_B0, obs, h0, true);
  policyLayer(RL_W1, RL_B1, h0, h1, true);
  policyLayer(RL_W2, RL_B2, h1, act, false);
  for (int i = 0; i < 2; i++) act[i] = act[i] > 1 ? 1 : act[i] < -1 ? -1 : act[i];
}
"""
open(sys.argv[2], "w").write(s)
