"""线程安全的队伍快照。

识别线程（AnalysisWorker）与 UI 线程共用：识别线程每帧只取一次引用，不持锁做 OCR。
"""
import threading


class TeamSnapshot:
    __slots__ = ("my_team", "opp_team", "version")

    def __init__(self, my_team=None, opp_team=None, version=0):
        self.my_team = my_team
        self.opp_team = opp_team
        self.version = version

    def species_names(self):
        """双方 12 只的中文名/英文名/昵称（去重）。"""
        names = []
        for team in (self.my_team, self.opp_team):
            if team is None:
                continue
            for p in team.roster:
                for name in (p.name_zh, p.name, p.nickname):
                    if name and name not in names:
                        names.append(name)
        return names

    def is_empty(self):
        return not (self.my_team and self.my_team.roster) and \
            not (self.opp_team and self.opp_team.roster)


class TeamContext:
    def __init__(self):
        self._lock = threading.Lock()
        self._my_team = None
        self._opp_team = None
        self._version = 0

    def set_my_team(self, team):
        with self._lock:
            self._my_team = team
            self._version += 1

    def set_opp_team(self, team):
        with self._lock:
            self._opp_team = team
            self._version += 1

    def snapshot(self):
        with self._lock:
            return TeamSnapshot(self._my_team, self._opp_team, self._version)

    def clear_opp(self):
        with self._lock:
            self._opp_team = None
            self._version += 1
