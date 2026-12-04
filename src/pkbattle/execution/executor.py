"""按键执行(独立线程)"""
import queue
import time

import pyautogui

pyautogui.FAILSAFE = True     # 鼠标移到左上角紧急停止
pyautogui.PAUSE = 0.05


class Executor:
    def __init__(self):
        self.q = queue.Queue(maxsize=16)
        self.coords = {}         # {'battle_menu': (x,y), 'move_0': (x,y), ...}

    def submit(self, action):
        try:
            self.q.put_nowait(action)
        except queue.Full:
            pass

    def worker(self):
        while True:
            a = self.q.get()
            try:
                self._do(a)
            except Exception as e:
                print("[executor]", e)

    def _do(self, a):
        if a.type == "move":
            self._click("battle_menu")
            self._click("move_" + str(a.move))
        elif a.type == "switch":
            self._click("battle_menu")
            self._click("slot_%d" % a.target_slot)
        time.sleep(0.12)

    def _click(self, key):
        p = self.coords.get(key)
        if p:
            pyautogui.click(p[0], p[1])
