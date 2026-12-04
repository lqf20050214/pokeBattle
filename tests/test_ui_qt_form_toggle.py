"""队伍卡形态（Mega）切换验证（离屏）。

覆盖：
1. 点击形态按钮能命中（热区已换算到控件坐标，含右侧边缘）；
2. 切换后 `_view` 重建、名称/种族值变化、on_change 回调触发；
3. 再点一次回到基础形态；
4. 右上角勾选框热区仍正常。

    .venv/Scripts/python.exe tests/test_ui_qt_form_toggle.py
"""
import dataclasses
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
os.chdir(ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("OPENCV_VIDEOIO_PRIORITY_MSMF", "1")

from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pkbattle.config import ConfigManager
from pkbattle.team import store
from pkbattle.team.models import EvoForm
from pkbattle.ui_qt.team_panel import TeamCard

FAILS = []


def check(cond, label, detail=""):
    print("form: [%s] %s %s" % ("OK" if cond else "FAIL", label, detail))
    if not cond:
        FAILS.append(label)


def click_at(card, x, y):
    QTest.mouseClick(card, Qt.LeftButton, Qt.NoModifier,
                     QPoint(int(x), int(y)))
    QApplication.processEvents()


def main():
    app = QApplication(sys.argv)
    cfg = ConfigManager()
    team = store.current_team(cfg)
    if team is None or not team.roster:
        print("form: 没有可用队伍")
        return 2

    base = team.roster[0]
    base_stats = dict(base.stats or {})
    mega_stats = dict(base_stats)
    mega_stats["speed"] = (mega_stats.get("speed") or 100) + 50
    form = EvoForm(form_name="Mega", form_name_zh="超级形态",
                   base_stats=dict(base.base_stats or {}),
                   stats=mega_stats, ability=base.ability,
                   types=list(base.types or []), sprite=base.sprite)
    pokemon = dataclasses.replace(base, evoforms=[form])

    changes = []
    toggles = []
    card = TeamCard(side="my", on_change=lambda: changes.append(1),
                    on_toggle=lambda c: toggles.append(c))
    card.resize(320, 120)
    card.set_pokemon(pokemon)
    card.show()
    QApplication.processEvents()
    card.grab()          # 强制 paintEvent，生成热区
    QApplication.processEvents()

    rects = list(card._form_rects)
    check(len(rects) == 1, "形态按钮热区已生成", str(len(rects)))
    if not rects:
        return 1
    (x0, y0, x1, y1), _idx = rects[0]
    print("form: 热区=(%.1f,%.1f,%.1f,%.1f) 卡片宽=%d"
          % (x0, y0, x1, y1, card.width()))
    check(x1 <= card.width() + 1, "热区在卡片范围内", "x1=%s" % x1)

    base_name = card._view.get("name")
    base_speed = card._view["stats"].get("speed")

    # 点热区中心
    click_at(card, (x0 + x1) / 2.0, (y0 + y1) / 2.0)
    check(card._form_index == 1, "点击中心后切到形态 1",
          str(card._form_index))
    check(card._view.get("name") == "超级形态", "视图名称已重建",
          str(card._view.get("name")))
    check(card._view["stats"].get("speed") == mega_stats["speed"],
          "种族值已切换", str(card._view["stats"].get("speed")))
    check(bool(changes), "on_change 回调已触发", str(len(changes)))

    # 点热区最右边缘（旧实现会漏掉这一段）
    click_at(card, x1 - 1, (y0 + y1) / 2.0)
    check(card._form_index == 0, "点右边缘能切回基础形态",
          str(card._form_index))
    check(card._view.get("name") == base_name, "视图名称恢复", base_name)
    check(card._view["stats"].get("speed") == base_speed,
          "种族值恢复", str(base_speed))

    # 勾选框热区
    check(card._check_rect is not None, "勾选框热区已生成")
    if card._check_rect:
        cx0, cy0, cx1, cy1 = card._check_rect
        click_at(card, (cx0 + cx1) / 2.0, (cy0 + cy1) / 2.0)
        check(len(toggles) == 1, "勾选框点击命中", str(len(toggles)))

    card.close()
    QTimer.singleShot(30, app.quit)
    app.exec()
    print("form: %d failed" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
