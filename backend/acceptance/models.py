"""验收用例的数据结构。"""

from dataclasses import dataclass, field


@dataclass
class AcceptanceCase:
    """
    一条验收用例。

    - turns：用户依次说的话（单轮只有一条；多轮剧本 3–5 条）。
    - relationship_status：本轮开始时小星与知夏的关系状态。
    - setup：可选的隔离环境准备（都在临时数据目录里进行，不碰真实数据）：
        memories: [{"slot": "school", "value": "西安电子科技大学"}, ...]
        history:  [{"role": "user"/"assistant", "content": "...", "age_hours": 3.0}, ...]
        new_engine: True 表示写入记忆后重建引擎（模拟重启，只保留已落盘内容）
        hour: 0–23，固定“当前小时”用于深夜/时段类场景（只影响提示词里的时段与此刻参考）
    - checks：自动硬检查（只拦明确错误，不评价文风）：
        forbid: 不得出现的词
        require_any: 至少出现其中一个
        relationship_after: 本轮结束后的关系状态
        memory_contains / memory_absent: 记忆写入检查
    - notes：给人工读感评审的观察提示，不是“标准答案”。
    """

    id: str
    category: str
    title: str
    turns: tuple
    suite: str = "fixed"
    relationship_status: str = "dating"
    setup: dict = field(default_factory=dict)
    checks: dict = field(default_factory=dict)
    notes: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "category": self.category,
            "title": self.title,
            "suite": self.suite,
            "turns": list(self.turns),
            "relationship_status": self.relationship_status,
            "setup": self.setup,
            "checks": self.checks,
            "notes": self.notes,
        }
