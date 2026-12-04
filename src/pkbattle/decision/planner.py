"""动作决策"""
from dataclasses import dataclass
from typing import Optional


@dataclass
class Action:
    type: str            # move|switch|item|wait
    move: Optional[str] = None
    target_slot: Optional[int] = None
    item: Optional[str] = None
    hold_frames: int = 3


class ActionPlanner:
    """我方队伍预配置 + 对手模型 -> 动作。

    TODO:
      1. 接 config.json 的 rules (when/do)
      2. 接伤害计算器, 算"这一击能不能秒"
      3. 受 allowed_actions (阶段白名单) 约束
    """

    def __init__(self, config, kb=None):
        self.config = config or {}
        self.kb = kb or {}

    def plan(self, my_state, opp_model, log_state, allowed_actions=None):
        # 默认: 按 priority 选第一个招式
        active = (my_state or {}).get("active") or {}
        for mv in active.get("priority", active.get("moves", [])):
            if allowed_actions and "pick_move" not in allowed_actions:
                break
            return Action(type="move", move=mv)
        return Action(type="wait")
