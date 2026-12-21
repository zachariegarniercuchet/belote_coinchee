"""Inférence NumPy du réseau appris (politique seulement), sans torch.

Architecture (dépôt de recherche `formalisme_coinche`, `src/agent/model.py`) :
- deux vecteurs publics z (un par camp, 128) mis à jour après chaque action publique : l'événement
  est encodé (Linear + ReLU), puis le GRU du camp qui vient d'agir reçoit [événement, z de l'autre camp] ;
- décision : tronc MLP (3 × 512, ReLU) sur [ma main, état public, z de mon camp, z adverse], puis
  logits sur les actions (83 pour v1/v2, 111 pour v3 avec SA/TA), masqués par les coups légaux.
Les poids sont exportés par `scripts/export_numpy_bot.py` du dépôt de recherche. Les options
`extra_feats` et `sata` sont lues dans `meta` : les blocs d'observation correspondants ne sont
ajoutés que si le réseau a été entraîné avec.
"""
from __future__ import annotations

import json

import numpy as np


def _sigmoid(x):
    return 1.0 / (1.0 + np.exp(-x))


class NeuroNet:
    def __init__(self, path: str):
        with np.load(path) as f:
            self.meta = json.loads(str(f["meta"]))
            w = {k.replace("__", "."): f[k].astype(np.float32) for k in f.files if k != "meta"}
        self.z0 = w["z0"]
        self.e_w, self.e_b = w["event_enc.0.weight"], w["event_enc.0.bias"]
        self.g_wi, self.g_wh = w["gru_self.weight_ih"], w["gru_self.weight_hh"]
        self.g_bi, self.g_bh = w["gru_self.bias_ih"], w["gru_self.bias_hh"]
        self.trunk = [(w[f"trunk.{i}.weight"], w[f"trunk.{i}.bias"]) for i in (0, 2, 4)]
        self.pi_w, self.pi_b = w["pi.weight"], w["pi.bias"]
        self.n_actions = int(self.pi_b.shape[0])
        self.extra_feats = bool(self.meta.get("extra_feats", False))
        self.sata = bool(self.meta.get("sata", False))

    def init_z(self) -> np.ndarray:
        return np.stack([self.z0, self.z0]).copy()  # (2, d) : z[camp]

    def update_z(self, z: np.ndarray, ev: np.ndarray, team: int) -> np.ndarray:
        """GRUCell (convention PyTorch : portes r, z, n) du camp acteur ; l'autre camp ne change pas."""
        e = np.maximum(self.e_w @ ev + self.e_b, 0.0)
        x = np.concatenate([e, z[1 - team]])
        h = z[team]
        gi = self.g_wi @ x + self.g_bi
        gh = self.g_wh @ h + self.g_bh
        d = len(h)
        r = _sigmoid(gi[:d] + gh[:d])
        u = _sigmoid(gi[d:2 * d] + gh[d:2 * d])
        n = np.tanh(gi[2 * d:] + r * gh[2 * d:])
        out = z.copy()
        out[team] = (1.0 - u) * n + u * h
        return out

    def logits(self, priv: np.ndarray, pub: np.ndarray, z_mine: np.ndarray, z_theirs: np.ndarray,
               legal: np.ndarray) -> np.ndarray:
        h = np.concatenate([priv, pub, z_mine, z_theirs]).astype(np.float32)
        for wt, b in self.trunk:
            h = np.maximum(wt @ h + b, 0.0)
        lg = self.pi_w @ h + self.pi_b
        return np.where(legal, lg, -1e9)
