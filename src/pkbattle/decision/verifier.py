"""预测 vs 实测 校验闭环"""


class Verifier:
    def __init__(self, kb=None, tolerance=0.12):
        self.kb = kb or {}
        self.tolerance = tolerance
        self.mismatch_log = []

    def verify(self, my_state, opp_model, expected_damage, actual_damage):
        if not expected_damage or not actual_damage:
            return None
        err = abs(expected_damage - actual_damage) / max(expected_damage, 1)
        if err <= self.tolerance:
            return {"ok": True, "error": err}
        reason = ("miss" if actual_damage == 0 else
                  "critical" if actual_damage > expected_damage * 1.6 else
                  "resisted" if actual_damage < expected_damage * 0.6 else
                  "model_drift")
        self.mismatch_log.append({"expected": expected_damage,
                                   "actual": actual_damage,
                                   "error": err, "reason": reason})
        return {"ok": False, "error": err, "reason": reason}

    def cross_check(self, log_event, hp_changes):
        """日志说受伤 N 点, HP 条应相应下降。"""
        if not log_event or log_event.kind != "damage" or not log_event.value:
            return None
        if not hp_changes:
            return {"ok": False, "reason": "日志说受伤但HP条没动"}
        return {"ok": True}
