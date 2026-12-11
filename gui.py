"""autoblog 데스크톱 앱 (CustomTkinter).

탭: 편집(주제별 글·미디어) / 대기열(queue.csv) / 실행(main.py 실행·로그).
실행: python gui.py  (또는 gui.bat)
"""
import os
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import customtkinter as ctk
import yaml
from PIL import Image

import ai_writer
import image_mutator
import queue_store
import topics
from common import IMAGE_EXT, VIDEO_EXT
from tools import enqueue

ROOT = topics.ROOT
NEED_TOPIC = "먼저 왼쪽 목록에서 주제를 선택하거나, '＋ 새 주제'로 주제를 만드세요."
_ROOT = [None]  # 메인 창. 대화상자를 항상 메인 창 위에 띄우기 위해 parent 로 넘긴다


def yesno(title, msg, **kw):
    kw.setdefault("parent", _ROOT[0])
    return messagebox.askyesno(title, msg, **kw)


def showerror(title, msg, **kw):
    kw.setdefault("parent", _ROOT[0])
    return messagebox.showerror(title, msg, **kw)


def showinfo(title, msg, **kw):
    kw.setdefault("parent", _ROOT[0])
    return messagebox.showinfo(title, msg, **kw)


ctk.set_appearance_mode("light")
ctk.set_default_color_theme("blue")
FONT = ("맑은 고딕", 13)
CAPTION_MAX, HASHTAG_MAX = 2200, 30
STATUS_COLOR = {"pending": "#1f6aa5", "done": "#2e8b57", "draft": "#2e8b57", "dry": "#888888", "failed": "#c0392b"}


def load_accounts() -> list[str]:
    try:
        cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
        return [a["name"] for a in cfg.get("accounts", [])]
    except Exception:
        return []


# ---------------------------------------------------------------- 편집
class MediaPanel(ctk.CTkFrame):
    """media/ 의 이미지·영상 목록: 추가, 삭제, 순서 변경 (순서는 인스타 게시 순서)."""

    def __init__(self, master, on_change):
        super().__init__(master, fg_color="transparent")
        self.topic = None
        self.on_change = on_change
        self._imgs = []  # CTkImage 참조 유지
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 6))
        ctk.CTkButton(bar, text="파일 추가…", width=100, font=FONT, command=self.add).pack(side="left")
        ctk.CTkLabel(bar, text="  순서 = 인스타 게시 순서 (네이버 본문은 [[image:...]] 위치로 결정)", font=FONT,
                     text_color="#666").pack(side="left")
        self.list = ctk.CTkScrollableFrame(self)
        self.list.pack(fill="both", expand=True)

    def load(self, topic):
        self.topic = topic
        self.refresh()

    def refresh(self):
        for w in self.list.winfo_children():
            w.destroy()
        self._imgs.clear()
        if not self.topic:
            return
        files = topics.media_files(self.topic)
        if not files:
            ctk.CTkLabel(self.list, text="아직 미디어가 없습니다. '파일 추가…' 로 이미지·영상을 넣으세요.",
                         font=FONT, text_color="#888").pack(pady=30)
        for i, f in enumerate(files):
            row = ctk.CTkFrame(self.list)
            row.pack(fill="x", pady=3, padx=2)
            thumb = self._thumb(f)
            lbl = ctk.CTkLabel(row, text="" if thumb else "🎬", image=thumb, width=88, height=88, font=("", 28))
            lbl.pack(side="left", padx=6, pady=4)
            kind = "영상" if f.suffix.lower() in VIDEO_EXT else "이미지"
            info = f"{i + 1}. {f.name}\n{kind} · {f.stat().st_size / 1024:.0f} KB"
            ctk.CTkLabel(row, text=info, font=FONT, justify="left", anchor="w").pack(side="left", padx=8, fill="x", expand=True)
            ctk.CTkButton(row, text="▲", width=34, command=lambda n=f.name: self.move(n, -1)).pack(side="left", padx=2)
            ctk.CTkButton(row, text="▼", width=34, command=lambda n=f.name: self.move(n, 1)).pack(side="left", padx=2)
            ctk.CTkButton(row, text="삭제", width=54, fg_color="#c0392b", hover_color="#992d22",
                          command=lambda n=f.name: self.delete(n)).pack(side="left", padx=(2, 8))

    def _thumb(self, path):
        if path.suffix.lower() not in IMAGE_EXT:
            return None
        try:
            im = Image.open(path)
            im.thumbnail((88, 88))
            ci = ctk.CTkImage(light_image=im, size=im.size)
            self._imgs.append(ci)
            return ci
        except Exception:
            return None

    def add(self):
        if not self.topic:
            showinfo("주제 선택", NEED_TOPIC)
            return
        paths = filedialog.askopenfilenames(
            title="이미지·영상 선택",
            filetypes=[("이미지/영상", "*.jpg *.jpeg *.png *.webp *.mp4 *.mov"), ("모든 파일", "*.*")])
        if not paths:
            return
        try:
            topics.add_media(self.topic, paths)
        except ValueError as e:
            showerror("추가 실패", str(e))
        self.refresh()
        self.on_change()

    def move(self, name, delta):
        topics.move_media(self.topic, name, delta)
        self.refresh()
        self.on_change()

    def delete(self, name):
        if yesno("삭제", f"{name} 파일을 삭제할까요?\n(복구할 수 없습니다)"):
            topics.delete_media(self.topic, name)
            self.refresh()
            self.on_change()


class AIPanel(ctk.CTkFrame):
    """주제·프롬프트·말투·분량·사진을 주면 Claude 가 제목/네이버 본문/인스타 캡션을 써서 입력칸에 채운다."""

    def __init__(self, master, editor):
        super().__init__(master, fg_color="transparent")
        self.ed = editor
        self.q = queue.Queue()
        self.busy = False
        self.backup = None
        self.topic = None

        ctk.CTkLabel(self, text="주제 / 프롬프트  (무엇에 대한 글인지, 꼭 넣을 내용·경험·정보를 구체적으로)", font=FONT).pack(anchor="w")
        self.prompt = ctk.CTkTextbox(self, height=100, font=FONT, wrap="word")
        self.prompt.pack(fill="x", pady=(2, 8))

        r1 = ctk.CTkFrame(self, fg_color="transparent")
        r1.pack(fill="x", pady=2)
        ctk.CTkLabel(r1, text="말투", font=FONT, width=60, anchor="w").pack(side="left")
        self.tone = ctk.CTkOptionMenu(r1, values=[t["name"] for t in ai_writer.load_tones()], width=180, font=FONT)
        self.tone.pack(side="left")
        ctk.CTkButton(r1, text="프리셋 편집", width=90, font=FONT, command=self.edit_presets).pack(side="left", padx=8)
        ctk.CTkLabel(r1, text="작성 방식", font=FONT).pack(side="left", padx=(14, 6))
        self.mode_labels = {m["label"]: k for k, m in ai_writer.MODES.items()}
        self.mode = ctk.CTkOptionMenu(r1, values=list(self.mode_labels), width=190, font=FONT)
        self.mode.set(ai_writer.MODES[ai_writer.DEFAULT_MODE]["label"])
        self.mode.pack(side="left")

        r2 = ctk.CTkFrame(self, fg_color="transparent")
        r2.pack(fill="x", pady=2)
        ctk.CTkLabel(r2, text="분량", font=FONT, width=60, anchor="w").pack(side="left")
        self.naver_len = ctk.CTkEntry(r2, width=70, font=FONT)
        self.naver_len.pack(side="left")
        ctk.CTkLabel(r2, text="자 (네이버)   ", font=FONT).pack(side="left")
        self.ig_len = ctk.CTkEntry(r2, width=70, font=FONT)
        self.ig_len.pack(side="left")
        ctk.CTkLabel(r2, text="자 (인스타 캡션)   ", font=FONT).pack(side="left")
        self.th_len = ctk.CTkEntry(r2, width=70, font=FONT)
        self.th_len.pack(side="left")
        ctk.CTkLabel(r2, text="자 (스레드, 500 이하)", font=FONT).pack(side="left")

        r3 = ctk.CTkFrame(self, fg_color="transparent")
        r3.pack(fill="x", pady=2)
        ctk.CTkLabel(r3, text="키워드", font=FONT, width=60, anchor="w").pack(side="left")
        self.keywords = ctk.CTkEntry(r3, font=FONT, placeholder_text="쉼표로 구분 (선택)")
        self.keywords.pack(side="left", fill="x", expand=True)
        self.naver_len.insert(0, "5500")  # 주제 선택 전에도 빈 칸이 되지 않게 기본값
        self.ig_len.insert(0, "300")
        self.th_len.insert(0, "300")

        r4 = ctk.CTkFrame(self, fg_color="transparent")
        r4.pack(fill="x", pady=(6, 2))
        self.v_naver, self.v_ig, self.v_img = tk.BooleanVar(value=True), tk.BooleanVar(value=True), tk.BooleanVar(value=True)
        self.v_th = tk.BooleanVar(value=False)  # 스레드는 공개 게시라서 기본은 꺼 둔다
        ctk.CTkLabel(r4, text="작성", font=FONT, width=60, anchor="w").pack(side="left")
        ctk.CTkCheckBox(r4, text="네이버", variable=self.v_naver, font=FONT, width=70).pack(side="left", padx=(0, 10))
        ctk.CTkCheckBox(r4, text="인스타", variable=self.v_ig, font=FONT, width=70).pack(side="left", padx=(0, 10))
        ctk.CTkCheckBox(r4, text="스레드", variable=self.v_th, font=FONT, width=70).pack(side="left", padx=(0, 20))
        self.img_cb = ctk.CTkCheckBox(r4, text="사진 참고", variable=self.v_img, font=FONT, width=90)
        self.img_cb.pack(side="left")
        self.img_lbl = ctk.CTkLabel(r4, text="", font=FONT, text_color="#c0392b")
        self.img_lbl.pack(side="left", padx=6)

        r5 = ctk.CTkFrame(self, fg_color="transparent")
        r5.pack(fill="x", pady=(10, 4))
        self.gen_btn = ctk.CTkButton(r5, text="✨ 생성", width=110, font=FONT, fg_color="#2e8b57", hover_color="#236b43",
                                     command=self.start)
        self.gen_btn.pack(side="left")
        self.undo_btn = ctk.CTkButton(r5, text="되돌리기", width=90, font=FONT, state="disabled", command=self.undo)
        self.undo_btn.pack(side="left", padx=8)
        ctk.CTkButton(r5, text="⚡ 여러 글 일괄 생성", width=140, font=FONT, fg_color="#1f6aa5",
                      command=self.open_batch_dialog).pack(side="left", padx=(0, 8))
        self.prog = ctk.CTkProgressBar(r5, mode="indeterminate", width=140)
        self.state_lbl = ctk.CTkLabel(r5, text="", font=FONT, text_color="#555")
        self.state_lbl.pack(side="left", padx=8)

        # 결과 보기: 생성되면 여기에 바로 표시되고, 같은 내용이 '네이버'/'인스타그램' 탭 입력칸에도 채워진다
        self.res = ctk.CTkTabview(self, height=240)
        self.res.pack(fill="both", expand=True, pady=(6, 0))
        for t in ("네이버 결과", "인스타 결과", "스레드 결과", "로그"):
            self.res.add(t)
        for key, tab, target in (("prev_naver", "네이버 결과", "네이버"), ("prev_ig", "인스타 결과", "인스타그램"),
                                 ("prev_th", "스레드 결과", "스레드")):
            bar = ctk.CTkFrame(self.res.tab(tab), fg_color="transparent")
            bar.pack(fill="x", pady=(0, 4))
            ctk.CTkButton(bar, text=f"'{target}' 탭에서 수정하기", width=150, font=FONT,
                          command=lambda t=target: self.ed.tabs.set(t)).pack(side="left")
            ctk.CTkLabel(bar, text="  (이 화면은 미리보기입니다. 수정은 해당 탭에서)", font=FONT,
                         text_color="#666").pack(side="left")
            box = ctk.CTkTextbox(self.res.tab(tab), font=FONT, wrap="word")
            box.pack(fill="both", expand=True)
            box.insert("1.0", "아직 생성된 결과가 없습니다. 위에서 [✨ 생성]을 누르세요.")
            setattr(self, key, box)
        self.out = ctk.CTkTextbox(self.res.tab("로그"), font=FONT, wrap="word")
        self.out.pack(fill="both", expand=True)
        self._out("생성 결과는 '네이버/인스타/스레드 결과' 탭에 표시되고, 각 플랫폼 탭 입력칸에도 채워집니다.\n"
                  "읽고 고친 뒤 [저장] → [대기열에 등록] 하세요.\n"
                  "※ 사실(가격·상호·효능 등)은 AI가 확인할 수 없으니 반드시 직접 검토하세요.\n")

    # ---- 상태 ----
    def get_state(self) -> dict:
        return {"prompt": self.prompt.get("1.0", "end-1c"), "tone": self.tone.get(), "mode": self.mode_labels[self.mode.get()],
                "naver_len": self.naver_len.get(), "ig_len": self.ig_len.get(), "th_len": self.th_len.get(),
                "keywords": self.keywords.get()}

    def set_state(self, s: dict, topic):
        self.topic = topic
        self.prompt.delete("1.0", "end")
        self.prompt.insert("1.0", s.get("prompt", ""))
        tones = [t["name"] for t in ai_writer.load_tones()]
        self.tone.configure(values=tones)
        self.tone.set(s.get("tone") if s.get("tone") in tones else tones[0])
        self.mode.set(ai_writer.MODES.get(s.get("mode"), ai_writer.MODES[ai_writer.DEFAULT_MODE])["label"])
        for e, v, d in ((self.naver_len, s.get("naver_len"), "5500"), (self.ig_len, s.get("ig_len"), "300"),
                        (self.th_len, s.get("th_len"), "300")):
            e.delete(0, "end")
            e.insert(0, v or d)
        self.keywords.delete(0, "end")
        self.keywords.insert(0, s.get("keywords", ""))
        self.refresh_image_info(reset_check=True)

    def refresh_image_info(self, reset_check=False):
        """'사진 참고 (N장)' 표시를 현재 media/ 내용에 맞춘다. 사진을 추가/삭제할 때도 호출된다."""
        topic = self.topic
        n = sum(1 for f in topics.media_files(topic) if f.suffix.lower() in IMAGE_EXT) if topic else 0
        sent = min(n, ai_writer.load_ai_config()["max_images"])
        self.img_cb.configure(text=f"사진 참고 ({n}장)")
        extra = f" · 앞의 {sent}장만 전송" if n > sent else ""
        self.img_lbl.configure(text=f"※ 사진이 AI API 로 전송됩니다{extra}" if n else "")
        if reset_check:
            self.v_img.set(n > 0)
        elif n == 0:
            self.v_img.set(False)

    def _out(self, text):
        self.out.insert("end", text)
        self.out.see("end")

    @staticmethod
    def _set_preview(box, text):
        box.delete("1.0", "end")
        box.insert("1.0", text)

    # ---- 생성 ----
    def start(self):
        if self.busy:
            return
        if not self.ed.topic:
            self.state_lbl.configure(text="⚠ 주제가 선택되지 않았습니다", text_color="#c0392b")
            showinfo("주제 선택", NEED_TOPIC)
            return
        plats = [p for p, v in (("naver", self.v_naver), ("instagram", self.v_ig), ("threads", self.v_th)) if v.get()]
        try:
            n_len, i_len = int(self.naver_len.get() or 5500), int(self.ig_len.get() or 300)
            t_len = int(self.th_len.get() or 300)
        except ValueError:
            showerror("분량", "분량은 숫자로 입력하세요.")
            return
        if t_len > ai_writer.THREADS_MAX:
            self.th_len.delete(0, "end")
            self.th_len.insert(0, str(ai_writer.THREADS_MAX))
            t_len = ai_writer.THREADS_MAX  # 스레드는 500자까지만 가능
        # 확인창 없이 바로 덮어쓴다 (모달 대화상자가 뒤에 숨으면 앱이 멈춘 것처럼 보임). [되돌리기]로 복구 가능.
        tone = next((t for t in ai_writer.load_tones() if t["name"] == self.tone.get()), ai_writer.load_tones()[0])
        args = dict(topic=self.ed.topic, prompt=self.prompt.get("1.0", "end-1c"), tone=tone, platforms=plats,
                    naver_chars=n_len, ig_chars=i_len, threads_chars=t_len, keywords=self.keywords.get(),
                    use_images=self.v_img.get(), mode=self.mode_labels[self.mode.get()])
        self.backup = (self.ed.title_var.get(), self.ed.naver.get("1.0", "end-1c"), self.ed.ig.get("1.0", "end-1c"),
                       self.ed.threads.get("1.0", "end-1c"))
        self.busy = True
        self.gen_btn.configure(state="disabled", text="생성 중…")
        self.prog.pack(side="left", padx=(10, 0), before=self.state_lbl)
        self.prog.start()
        self.state_lbl.configure(text="AI 가 작성하는 중입니다 (보통 수 초~30초 걸립니다)", text_color="#555")
        self.res.set("로그")
        self._out("\n[시작] 생성 요청을 보냈습니다…\n")
        threading.Thread(target=self._worker, args=(args,), daemon=True).start()
        self.after(200, self._poll)

    def _worker(self, args):
        try:
            self.q.put(("ok", ai_writer.generate(**args), args["platforms"]))
        except ai_writer.AIError as e:
            self.q.put(("err", str(e), None))
        except Exception as e:  # 예기치 못한 오류도 화면에 표시
            self.q.put(("err", f"{type(e).__name__}: {e}", None))

    def _poll(self):
        try:
            kind, payload, plats = self.q.get_nowait()
        except queue.Empty:
            self.after(200, self._poll)
            return
        self.busy = False
        self.gen_btn.configure(state="normal", text="✨ 생성")
        self.prog.stop()
        self.prog.pack_forget()
        self.state_lbl.configure(text="")
        if kind == "err":
            self.state_lbl.configure(text="❌ 생성 실패 — '로그' 탭을 확인하세요", text_color="#c0392b")
            self._out(f"\n[실패] {payload}\n")
            if "API 키" in payload and yesno("API 키", payload + "\n\nconfig.yaml 을 열까요?"):
                os.startfile(ROOT / "config.yaml")
            else:
                showerror("생성 실패", payload)
            return
        self.apply(payload, plats)

    def apply(self, r, plats):
        ed = self.ed
        if "naver" in plats:
            if r["title"]:
                ed.title_var.set(r["title"])
            ed.naver.delete("1.0", "end")
            ed.naver.insert("1.0", r["naver_body"])
        if "instagram" in plats:
            ed.ig.delete("1.0", "end")
            ed.ig.insert("1.0", r["instagram_caption"])
        if "threads" in plats:
            ed.threads.delete("1.0", "end")
            ed.threads.insert("1.0", r["threads_post"])
        ed.update_counts()
        self.undo_btn.configure(state="normal")
        # 미리보기 (이 탭 안에서 바로 확인)
        self._set_preview(self.prev_naver, f"제목: {r['title']}\n\n{r['naver_body']}" if "naver" in plats
                          else "이번에는 네이버를 작성하지 않았습니다.")
        self._set_preview(self.prev_ig, r["instagram_caption"] if "instagram" in plats
                          else "이번에는 인스타그램을 작성하지 않았습니다.")
        self._set_preview(self.prev_th, r["threads_post"] if "threads" in plats
                          else "이번에는 스레드를 작성하지 않았습니다.")
        first = next(tab for key, tab in (("naver", "네이버 결과"), ("instagram", "인스타 결과"), ("threads", "스레드 결과"))
                     if key in plats)
        self.res.set(first)
        guess = len(r.get("unverified") or [])
        done = "✅ 생성 완료 — 아래 결과 탭에서 확인"
        if guess:
            done += f"  ⚠ 추정 문장 {guess}개 (로그 탭에서 확인)"
        self.state_lbl.configure(text=done, text_color="#2e8b57" if not guess else "#b9770e")
        u = r["usage"]
        self._out(f"\n[완료] 모델 {r['model']} · 입력 {u['input']:,} / 출력 {u['output']:,} 토큰\n")
        for w in r["warnings"]:
            self._out(f"  ⚠ {w}\n")
        if r["notes"]:
            self._out(f"  AI 메모: {r['notes']}\n")
        self.ed.app.status("AI 글이 생성되었습니다. 검토·수정 후 저장하세요")

    def undo(self):
        if not self.backup:
            return
        t, n, i, th = self.backup
        self.ed.title_var.set(t)
        for box, text in ((self.ed.naver, n), (self.ed.ig, i), (self.ed.threads, th)):
            box.delete("1.0", "end")
            box.insert("1.0", text)
        self.ed.update_counts()
        self.backup = None
        self.undo_btn.configure(state="disabled")
        self._out("\n[되돌림] 생성 이전 내용으로 복구했습니다.\n")

    def open_batch_dialog(self):
        self.ed.app.tabs.set("일괄 생성")

    # ---- 말투 프리셋 편집 ----
    def edit_presets(self):
        dlg = ctk.CTkToplevel(self)
        dlg.title("말투 프리셋")
        dlg.geometry("460x380")
        dlg.transient(self.winfo_toplevel())
        dlg.after(100, dlg.grab_set)
        tones = ai_writer.load_tones()
        NEW = "(새 프리셋)"
        sel = ctk.CTkOptionMenu(dlg, values=[t["name"] for t in tones] + [NEW], font=FONT)
        sel.pack(fill="x", padx=16, pady=(14, 6))
        ctk.CTkLabel(dlg, text="이름", font=FONT).pack(anchor="w", padx=16)
        name = ctk.CTkEntry(dlg, font=FONT)
        name.pack(fill="x", padx=16, pady=(0, 6))
        ctk.CTkLabel(dlg, text="말투 지시문 (AI 에게 그대로 전달됨)", font=FONT).pack(anchor="w", padx=16)
        ins = ctk.CTkTextbox(dlg, height=130, font=FONT, wrap="word")
        ins.pack(fill="x", padx=16, pady=(0, 8))

        def load(choice=None):
            t = next((x for x in tones if x["name"] == sel.get()), None)
            name.delete(0, "end")
            ins.delete("1.0", "end")
            if t:
                name.insert(0, t["name"])
                ins.insert("1.0", t["instruction"])

        def refresh(select):
            names = [t["name"] for t in tones]
            sel.configure(values=names + [NEW])
            sel.set(select if select in names else NEW)
            self.tone.configure(values=names or ["-"])
            if self.tone.get() not in names and names:
                self.tone.set(names[0])
            load()

        def save():
            n, i = name.get().strip(), ins.get("1.0", "end-1c").strip()
            if not n or not i:
                showerror("프리셋", "이름과 지시문을 모두 입력하세요.", parent=dlg)
                return
            old = sel.get()
            for t in tones:
                if t["name"] == old:
                    t["name"], t["instruction"] = n, i
                    break
            else:
                if any(t["name"] == n for t in tones):
                    showerror("프리셋", "같은 이름이 이미 있습니다.", parent=dlg)
                    return
                tones.append({"name": n, "instruction": i})
            ai_writer.save_tones(tones)
            refresh(n)

        def delete():
            if len(tones) <= 1 or sel.get() == NEW:
                return
            tones[:] = [t for t in tones if t["name"] != sel.get()]
            ai_writer.save_tones(tones)
            refresh(tones[0]["name"])

        sel.configure(command=load)
        bar = ctk.CTkFrame(dlg, fg_color="transparent")
        bar.pack(pady=6)
        ctk.CTkButton(bar, text="저장", width=80, font=FONT, command=save).pack(side="left", padx=6)
        ctk.CTkButton(bar, text="삭제", width=80, font=FONT, fg_color="#c0392b", hover_color="#992d22",
                      command=delete).pack(side="left", padx=6)
        ctk.CTkButton(bar, text="닫기", width=80, font=FONT, command=dlg.destroy).pack(side="left", padx=6)
        refresh(self.tone.get())


class Editor(ctk.CTkFrame):
    def __init__(self, master, app):
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.topic = None
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", pady=(0, 8))
        self.name_lbl = ctk.CTkLabel(head, text="← 왼쪽에서 주제를 선택하세요", font=("맑은 고딕", 18, "bold"),
                                     text_color="#c0392b")
        self.name_lbl.pack(side="left")
        ctk.CTkButton(head, text="주제 삭제", width=80, fg_color="#c0392b", hover_color="#992d22",
                      font=FONT, command=self.delete_topic).pack(side="right", padx=(6, 0))
        ctk.CTkButton(head, text="대기열에 등록", width=110, font=FONT, fg_color="#2e8b57", hover_color="#236b43",
                      command=self.enqueue_dialog).pack(side="right", padx=6)
        ctk.CTkButton(head, text="저장", width=70, font=FONT, command=self.save).pack(side="right", padx=6)

        trow = ctk.CTkFrame(self, fg_color="transparent")
        trow.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(trow, text="글 제목 (네이버)", font=FONT).pack(side="left")
        self.title_var = tk.StringVar()
        ctk.CTkEntry(trow, textvariable=self.title_var, font=FONT).pack(side="left", fill="x", expand=True, padx=8)

        self.tabs = ctk.CTkTabview(self)
        self.tabs.pack(fill="both", expand=True)
        for t in ("메모", "AI 작성", "네이버", "인스타그램", "스레드", "미디어"):
            self.tabs.add(t)

        self.memo = ctk.CTkTextbox(self.tabs.tab("메모"), font=FONT, wrap="word")
        self.memo.pack(fill="both", expand=True)
        self.ai = AIPanel(self.tabs.tab("AI 작성"), self)
        self.ai.pack(fill="both", expand=True)

        # 네이버
        nb = ctk.CTkFrame(self.tabs.tab("네이버"), fg_color="transparent")
        nb.pack(fill="x", pady=(0, 6))
        self.img_choice = ctk.CTkOptionMenu(nb, values=["(이미지 없음)"], width=220, font=FONT)
        self.img_choice.pack(side="left")
        ctk.CTkButton(nb, text="커서 위치에 이미지 삽입", font=FONT, command=self.insert_image).pack(side="left", padx=8)
        self.naver_count = ctk.CTkLabel(nb, text="", font=FONT)
        self.naver_count.pack(side="right")
        self.naver = ctk.CTkTextbox(self.tabs.tab("네이버"), font=FONT, wrap="word")
        self.naver.pack(fill="both", expand=True)
        self.naver.bind("<KeyRelease>", lambda e: self.update_counts())

        # 인스타
        ib = ctk.CTkFrame(self.tabs.tab("인스타그램"), fg_color="transparent")
        ib.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(ib, text="게시 형식", font=FONT).pack(side="left")
        self.ig_mode = ctk.CTkSegmentedButton(ib, values=["이미지 게시물", "릴스(영상)"], font=FONT)
        self.ig_mode.pack(side="left", padx=8)
        self.ig_count = ctk.CTkLabel(ib, text="", font=FONT)
        self.ig_count.pack(side="right")
        self.ig = ctk.CTkTextbox(self.tabs.tab("인스타그램"), font=FONT, wrap="word")
        self.ig.pack(fill="both", expand=True)
        self.ig.bind("<KeyRelease>", lambda e: self.update_counts())

        # 스레드
        tb = ctk.CTkFrame(self.tabs.tab("스레드"), fg_color="transparent")
        tb.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(tb, text="※ 공개 범위: 공개 · 500자 이하 · 해시태그 1개 이하 권장 · 사진/영상은 선택 (미디어 탭)",
                     font=FONT, text_color="#666").pack(side="left")
        self.th_count = ctk.CTkLabel(tb, text="", font=FONT)
        self.th_count.pack(side="right")
        self.threads = ctk.CTkTextbox(self.tabs.tab("스레드"), font=FONT, wrap="word")
        self.threads.pack(fill="both", expand=True)
        self.threads.bind("<KeyRelease>", lambda e: self.update_counts())

        self.media = MediaPanel(self.tabs.tab("미디어"), on_change=self.media_changed)
        self.media.pack(fill="both", expand=True)

    # ---- 주제 로드/저장 ----
    def load(self, topic):
        self.topic = topic
        self.name_lbl.configure(text=topic, text_color=("#1a1a1a", "#e0e0e0"))
        meta = topics.read_meta(topic)
        self.title_var.set(meta.get("title", ""))
        for box, text in ((self.memo, topics.read_memo(topic)),
                          (self.naver, topics.read_text(topic, "naver")),
                          (self.ig, topics.read_text(topic, "instagram")),
                          (self.threads, topics.read_text(topic, "threads"))):
            box.delete("1.0", "end")
            box.insert("1.0", text)
        self.ig_mode.set("릴스(영상)" if meta.get("ig_reel") else "이미지 게시물")
        self.media.load(topic)
        self.media_changed()
        self.update_counts()
        self.ai.set_state(meta.get("ai", {}), topic)
        self._snap = self._state()

    def _state(self):
        """화면에 입력된 내용 전체. 마지막 저장 이후 바뀌었는지 비교하는 데 쓴다."""
        return (self.memo.get("1.0", "end-1c"), self.naver.get("1.0", "end-1c"), self.ig.get("1.0", "end-1c"),
                self.threads.get("1.0", "end-1c"), self.title_var.get(), self.ig_mode.get(),
                tuple(sorted(self.ai.get_state().items())))

    def autosave(self) -> bool:
        """바뀐 내용이 있을 때만 저장한다. (다른 도구로 파일을 고친 경우 화면이 안 바뀌었으면 덮어쓰지 않는다)"""
        if not self.topic or not topics.topic_dir(self.topic).is_dir():
            return False
        if self._state() == getattr(self, "_snap", None):
            return False
        self.save(quiet=True)
        return True

    def save(self, quiet=False):
        if not self.topic or not topics.topic_dir(self.topic).is_dir():
            if not quiet:
                showinfo("주제 선택", NEED_TOPIC)
            return
        t = self.topic
        topics.write_memo(t, self.memo.get("1.0", "end-1c"))
        topics.write_text(t, "naver", self.naver.get("1.0", "end-1c"))
        topics.write_text(t, "instagram", self.ig.get("1.0", "end-1c"))
        topics.write_text(t, "threads", self.threads.get("1.0", "end-1c"))
        meta = topics.read_meta(t)
        meta["title"] = self.title_var.get().strip()
        meta["ig_reel"] = self.ig_mode.get() == "릴스(영상)"
        meta["ai"] = self.ai.get_state()
        topics.write_meta(t, meta)
        self._snap = self._state()
        self.app.refresh_topics()
        if not quiet:
            self.app.status("저장했습니다")

    def media_changed(self):
        self.ai.refresh_image_info()
        names = [f.name for f in topics.media_files(self.topic)] if self.topic else []
        imgs = [n for n in names if os.path.splitext(n)[1].lower() in IMAGE_EXT]
        self.img_choice.configure(values=imgs or ["(이미지 없음)"])
        self.img_choice.set(imgs[0] if imgs else "(이미지 없음)")

    def insert_image(self):
        name = self.img_choice.get()
        if name == "(이미지 없음)":
            showinfo("이미지 없음", "먼저 '미디어' 탭에서 이미지를 추가하세요.")
            return
        box = self.naver._textbox
        idx = box.index("insert")
        line_start = box.get(f"{idx} linestart", f"{idx} lineend").strip()
        prefix = "\n" if line_start else ""  # 줄 중간이면 줄바꿈해서 마커를 한 줄로 만든다
        box.insert("insert", f"{prefix}[[image:../media/{name}]]\n")
        self.update_counts()

    def update_counts(self):
        n = self.naver.get("1.0", "end-1c")
        imgs = len(re.findall(r"\[\[image:", n))
        self.naver_count.configure(text=f"{len(n)}자 · 이미지 {imgs}곳")
        c = self.ig.get("1.0", "end-1c")
        tags = len(re.findall(r"#\w+", c))
        bad = len(c) > CAPTION_MAX or tags > HASHTAG_MAX
        self.ig_count.configure(text=f"{len(c)}/{CAPTION_MAX}자 · 해시태그 {tags}/{HASHTAG_MAX}",
                                text_color="#c0392b" if bad else "#333")
        th = self.threads.get("1.0", "end-1c")
        th_tags = len(re.findall(r"#\w+", th))
        color = "#c0392b" if len(th) > ai_writer.THREADS_MAX else ("#b9770e" if th_tags > ai_writer.THREADS_HASHTAG_MAX else "#333")
        self.th_count.configure(text=f"{len(th)}/{ai_writer.THREADS_MAX}자 · 해시태그 {th_tags}/{ai_writer.THREADS_HASHTAG_MAX}",
                                text_color=color)

    def delete_topic(self):
        if not self.topic:
            showinfo("주제 선택", NEED_TOPIC)
            return
        if yesno("주제 삭제", f"'{self.topic}' 주제와 안의 글·이미지를 모두 삭제할까요?\n(복구할 수 없습니다)"):
            topics.delete_topic(self.topic)
            self.topic = None
            self.name_lbl.configure(text="← 왼쪽에서 주제를 선택하세요", text_color="#c0392b")
            self.app.refresh_topics()
            self.app.status("주제를 삭제했습니다")

    # ---- 대기열 등록 ----
    def enqueue_dialog(self):
        if not self.topic:
            showinfo("주제 선택", NEED_TOPIC)
            return
        self.save(quiet=True)
        accounts = load_accounts()
        if not accounts:
            showerror("계정 없음", "config.yaml 에 accounts 가 없습니다.\n설정 후 다시 시도하세요.")
            return
        dlg = ctk.CTkToplevel(self)
        dlg.title("대기열에 등록")
        dlg.geometry("340x350")
        dlg.transient(self.winfo_toplevel())
        dlg.after(100, dlg.grab_set)
        ctk.CTkLabel(dlg, text="계정", font=FONT).pack(anchor="w", padx=20, pady=(16, 2))
        acc = ctk.CTkOptionMenu(dlg, values=accounts, font=FONT)
        acc.pack(fill="x", padx=20)
        ctk.CTkLabel(dlg, text="플랫폼  (글이 작성된 플랫폼만 선택되어 있습니다)", font=FONT).pack(anchor="w", padx=20, pady=(12, 2))
        # 작성되지 않은 플랫폼은 기본으로 해제해 둔다 (등록 시 '작성되지 않은 글' 오류 방지)
        v_n, v_i, v_t = (tk.BooleanVar(value=topics.is_written(self.topic, p)) for p in ("naver", "instagram", "threads"))
        ctk.CTkCheckBox(dlg, text="네이버 블로그 (임시저장)", variable=v_n, font=FONT).pack(anchor="w", padx=24, pady=2)
        reel = self.ig_mode.get() == "릴스(영상)"
        ctk.CTkCheckBox(dlg, text="인스타그램 " + ("(릴스)" if reel else "(이미지 게시물)"),
                        variable=v_i, font=FONT).pack(anchor="w", padx=24, pady=2)
        ctk.CTkCheckBox(dlg, text="스레드 (공개로 바로 게시)", variable=v_t, font=FONT).pack(anchor="w", padx=24, pady=2)

        def ok():
            plats = [p for p, v in (("naver", v_n), ("instagram", v_i), ("threads", v_t)) if v.get()]
            try:
                msgs = enqueue.add_to_queue(self.topic, acc.get(), plats, self.title_var.get().strip(), reel)
            except ValueError as e:
                showerror("등록 실패", str(e), parent=dlg)
                return
            dlg.destroy()
            self.app.queue_tab.refresh()
            self.app.status(" / ".join(msgs))
            showinfo("대기열 등록", "\n".join(msgs))

        ctk.CTkButton(dlg, text="등록", font=FONT, fg_color="#2e8b57", hover_color="#236b43",
                      command=ok).pack(pady=20)


# ---------------------------------------------------------------- 일괄 생성 (커스텀 카테고리)
class BatchTab(ctk.CTkFrame):
    """카테고리별 커스텀 프롬프트로 여러 글을 병렬 생성하고 대기열 등록·연속 발행까지 처리."""

    CATS_PATH = ROOT / "batch_categories.json"
    DEFAULT_FORBIDDEN = "변호사, 대리, 무조건, 반드시, 100%"

    def __init__(self, master, app):
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.q = queue.Queue()
        self.tq = queue.Queue()
        self.running = False
        self.title_busy = False
        self.categories = self._load_categories()
        self.current_cat = self.categories[0]["name"]
        self.stage1_prompt = ai_writer.DEFAULT_STAGE1_PROMPT
        self.stage2_prompt = ai_writer.DEFAULT_STAGE2_PROMPT
        self.forbidden_words = self.DEFAULT_FORBIDDEN
        self.custom_longtails: list[str] = []
        self.region_list: list[str] = list(ai_writer.DEFAULT_REGIONS)
        self.used_suffixes: list[str] = []
        self.used_titles: list[str] = []
        self.last_suffix_map: dict[str, str] = {}
        self.last_kw_map: dict[str, str] = {}

        # 1) 상단 카테고리 바
        cbar = ctk.CTkFrame(self, fg_color="transparent")
        cbar.pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(cbar, text="카테고리", font=("맑은 고딕", 13, "bold")).pack(side="left")
        self.cat_menu = ctk.CTkOptionMenu(
            cbar, values=[c["name"] for c in self.categories], width=200, font=FONT, command=self.select_category)
        self.cat_menu.pack(side="left", padx=8)
        ctk.CTkButton(cbar, text="카테고리 저장", width=100, font=FONT, command=self.save_category).pack(side="left", padx=3)
        ctk.CTkButton(cbar, text="＋ 새 카테고리", width=105, font=FONT, fg_color="#1f6aa5",
                      command=self.new_category).pack(side="left", padx=3)
        ctk.CTkButton(cbar, text="삭제", width=60, font=FONT, fg_color="#c0392b", hover_color="#992d22",
                      command=self.delete_category).pack(side="left", padx=3)
        self.v_custom_sys = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(cbar, text="내 프롬프트를 최우선 적용 (기본 규칙 무시)", variable=self.v_custom_sys,
                        font=FONT).pack(side="right")

        # 1-1) 롱테일 제목 자동 생성 바 (2단계 생성 + 금지어/중복 필터)
        tbar = ctk.CTkFrame(self, fg_color="transparent")
        tbar.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(tbar, text="메인키워드", font=FONT).pack(side="left")
        self.main_kw_entry = ctk.CTkEntry(tbar, width=160, font=FONT, placeholder_text="예: 음주운전")
        self.main_kw_entry.pack(side="left", padx=(6, 10))
        ctk.CTkLabel(tbar, text="개수", font=FONT).pack(side="left")
        self.title_cnt_entry = ctk.CTkEntry(tbar, width=48, font=FONT)
        self.title_cnt_entry.pack(side="left", padx=(4, 8))
        self.gen_titles_btn = ctk.CTkButton(tbar, text="✨ 롱테일 제목 생성", width=145, font=FONT,
                                            fg_color="#1f6aa5", command=self.generate_titles)
        self.gen_titles_btn.pack(side="left", padx=(0, 6))
        self.title_cfg_btn = ctk.CTkButton(tbar, text="롱테일 설정 · 키워드목록 · 기존뒷말 (0)", width=250, font=FONT,
                                           fg_color="#555", hover_color="#333", command=self.edit_title_settings)
        self.title_cfg_btn.pack(side="left")
        self.v_region_prefix = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(tbar, text="전국 지역명 앞배치", variable=self.v_region_prefix, font=FONT).pack(
            side="left", padx=(10, 0))

        # 2) 중단 2열: 왼쪽 = 커스텀 프롬프트 지침 / 오른쪽 = 주제 목록
        mid = ctk.CTkFrame(self, fg_color="transparent")
        mid.pack(fill="both", expand=True, pady=(0, 6))
        mid.grid_columnconfigure(0, weight=1)
        mid.grid_columnconfigure(1, weight=1)
        mid.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(mid, text="본문 프롬프트 (모든 글에 공통 적용되는 본문 작성 지침)",
                     font=FONT, anchor="w").grid(row=0, column=0, sticky="w", padx=(0, 8))
        r_hdr = ctk.CTkFrame(mid, fg_color="transparent")
        r_hdr.grid(row=0, column=1, sticky="ew")
        ctk.CTkLabel(r_hdr, text="제목 프롬프트 (한 줄 = 글 1개)", font=FONT, anchor="w").pack(side="left")
        self.v_keep_title = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(r_hdr, text="입력한 제목 그대로 사용", variable=self.v_keep_title,
                        font=("맑은 고딕", 12)).pack(side="right")

        self.prompt_box = ctk.CTkTextbox(mid, font=FONT, wrap="word", height=180)
        self.prompt_box.grid(row=1, column=0, sticky="nsew", padx=(0, 8), pady=(2, 0))
        self.topics_box = ctk.CTkTextbox(mid, font=FONT, wrap="word", height=180)
        self.topics_box.grid(row=1, column=1, sticky="nsew", pady=(2, 0))

        # 3) 옵션 줄 1: 플랫폼 / 분량 / 제목 기반 본문 연동
        r1 = ctk.CTkFrame(self, fg_color="transparent")
        r1.pack(fill="x", pady=3)
        self.v_naver = tk.BooleanVar(value=True)
        self.v_ig = tk.BooleanVar(value=False)
        self.v_th = tk.BooleanVar(value=False)
        ctk.CTkLabel(r1, text="플랫폼", font=FONT).pack(side="left")
        ctk.CTkCheckBox(r1, text="네이버", variable=self.v_naver, font=FONT, width=70).pack(side="left", padx=(8, 4))
        ctk.CTkCheckBox(r1, text="인스타", variable=self.v_ig, font=FONT, width=70).pack(side="left", padx=4)
        ctk.CTkCheckBox(r1, text="스레드", variable=self.v_th, font=FONT, width=70).pack(side="left", padx=(4, 14))
        ctk.CTkLabel(r1, text="네이버 분량", font=FONT).pack(side="left")
        self.len_entry = ctk.CTkEntry(r1, width=65, font=FONT)
        self.len_entry.pack(side="left", padx=(4, 2))
        ctk.CTkLabel(r1, text="자", font=FONT).pack(side="left", padx=(0, 14))
        self.v_title_sync = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(r1, text="제목 맞춤 본문(키워드 과다반복 방지)", variable=self.v_title_sync,
                        font=FONT).pack(side="left")
        self.v_mix_format = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(r1, text="본문 4종 포맷 혼합", variable=self.v_mix_format,
                        font=FONT).pack(side="left", padx=(10, 0))

        # 4) 옵션 줄 2: 사진 폴더(1번~순서대로) / 장수 / RGB 변형
        r2 = ctk.CTkFrame(self, fg_color="transparent")
        r2.pack(fill="x", pady=3)
        ctk.CTkLabel(r2, text="사진 폴더 (번호순)", font=FONT).pack(side="left")
        self.img_dir_var = tk.StringVar()
        ctk.CTkEntry(r2, textvariable=self.img_dir_var, font=FONT,
                     placeholder_text="폴더의 사진을 1번부터 순서대로 배치").pack(side="left", fill="x", expand=True, padx=6)
        ctk.CTkButton(r2, text="폴더 선택…", width=85, font=FONT, command=self._pick_img_dir).pack(side="left", padx=(0, 8))
        ctk.CTkLabel(r2, text="글당 장수", font=FONT).pack(side="left")
        self.img_cnt_entry = ctk.CTkEntry(r2, width=48, font=FONT)
        self.img_cnt_entry.pack(side="left", padx=(4, 10))
        self.v_mutate = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(r2, text="사진 RGB 변형", variable=self.v_mutate, font=FONT).pack(side="left")

        # 4-1) 사진 1~7번별 링크 입력칸 (2열 그리드)
        r2b = ctk.CTkFrame(self, fg_color="transparent")
        r2b.pack(fill="x", pady=(2, 4))
        r2b.grid_columnconfigure(1, weight=1)
        r2b.grid_columnconfigure(3, weight=1)
        self.link_entries = []
        for idx in range(7):
            col_pair = 0 if idx < 4 else 1
            row_idx = idx if idx < 4 else idx - 4
            c_lbl = col_pair * 2
            c_ent = c_lbl + 1
            ctk.CTkLabel(r2b, text=f"{idx + 1}번 사진 링크", font=("맑은 고딕", 12), width=82, anchor="w").grid(
                row=row_idx, column=c_lbl, sticky="w", padx=(0 if col_pair == 0 else 12, 4), pady=2)
            ent = ctk.CTkEntry(r2b, font=("맑은 고딕", 12), height=26,
                               placeholder_text=f"{idx + 1}번 사진에 넣을 URL (선택)")
            ent.grid(row=row_idx, column=c_ent, sticky="ew", pady=2)
            self.link_entries.append(ent)

        def copy_first_link():
            v = self.link_entries[0].get().strip()
            for e in self.link_entries[1:]:
                e.delete(0, "end")
                if v:
                    e.insert(0, v)

        ctk.CTkButton(r2b, text="1번 링크 전체 적용", width=130, height=26, font=("맑은 고딕", 12),
                      fg_color="#555", hover_color="#333", command=copy_first_link).grid(
            row=3, column=3, sticky="w", pady=2)

        # 5) 실행 바
        r3 = ctk.CTkFrame(self, fg_color="transparent")
        r3.pack(fill="x", pady=(4, 4))
        accounts = load_accounts()
        self.v_enq = tk.BooleanVar(value=bool(accounts))
        ctk.CTkCheckBox(r3, text="대기열 등록", variable=self.v_enq, font=FONT).pack(side="left")
        self.acc_menu = ctk.CTkOptionMenu(r3, values=accounts or ["(계정 없음)"], width=100, font=FONT)
        self.acc_menu.pack(side="left", padx=6)
        self.v_autopub = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(r3, text="생성 후 바로 네이버 발행 시작", variable=self.v_autopub, font=FONT).pack(side="left", padx=(4, 12))
        ctk.CTkLabel(r3, text="동시 생성", font=FONT).pack(side="left")
        self.workers_menu = ctk.CTkOptionMenu(r3, values=["3", "5", "8", "10"], width=65, font=FONT)
        self.workers_menu.set("5")
        self.workers_menu.pack(side="left", padx=(4, 10))
        self.run_btn = ctk.CTkButton(r3, text="⚡ 일괄 생성 시작", font=FONT, fg_color="#2e8b57", hover_color="#236b43",
                                     command=self.start_batch)
        self.run_btn.pack(side="left")
        self.st_lbl = ctk.CTkLabel(r3, text="", font=FONT, text_color="#555")
        self.st_lbl.pack(side="left", padx=10)

        # 6) 진행 로그
        self.log = ctk.CTkTextbox(self, font=("Consolas", 12), wrap="word", height=150)
        self.log.pack(fill="both", expand=False)
        self.select_category(self.current_cat)

    def _load_categories(self) -> list[dict]:
        import json
        try:
            data = json.loads(self.CATS_PATH.read_text(encoding="utf-8"))
            cats = [c for c in data if c.get("name")]
            if cats:
                return cats
        except (OSError, ValueError):
            pass
        # 기존 guideline.txt / batch_settings.json 이 있으면 기본 카테고리로 이관
        guide = ""
        try:
            guide = (ROOT / "guideline.txt").read_text(encoding="utf-8").strip()
        except OSError:
            pass
        cfg = {}
        try:
            cfg = json.loads((ROOT / "batch_settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        default_prompt = guide or (
            "당신은 네이버 블로그 전문 작가입니다.\n"
            "- 독자가 읽기 편하게 소제목과 짧은 문단으로 구성하세요.\n"
            "- 과장되거나 상투적인 AI 문투('~에 대해 알아보겠습니다', '결론적으로')는 피하세요.\n"
            "- 경험과 실질적인 팁 위주로 자연스럽게 작성하세요."
        )
        return [{
            "name": "기본 네이버 블로그",
            "prompt": default_prompt,
            "custom_sys": True,
            "naver": True, "instagram": False, "threads": False,
            "naver_len": "5500", "keywords": "",
            "image_dir": cfg.get("image_dir", ""),
            "img_count": "7",
            "image_links": "",
            "mutate_rgb": True,
            "auto_publish": bool(cfg.get("auto_publish", False)),
            "workers": "5",
        }]

    def _write_categories(self):
        import json
        self.CATS_PATH.write_text(json.dumps(self.categories, ensure_ascii=False, indent=1), encoding="utf-8")

    def _collect_form(self, name: str) -> dict:
        return {
            "name": name,
            "prompt": self.prompt_box.get("1.0", "end-1c").strip(),
            "main_kw": self.main_kw_entry.get().strip(),
            "title_count": self.title_cnt_entry.get().strip() or "10",
            "stage1_prompt": self.stage1_prompt,
            "stage2_prompt": self.stage2_prompt,
            "forbidden_words": self.forbidden_words,
            "use_region_prefix": self.v_region_prefix.get(),
            "regions": list(self.region_list),
            "custom_longtails": list(self.custom_longtails),
            "used_suffixes": list(self.used_suffixes),
            "used_titles": list(self.used_titles),
            "custom_sys": self.v_custom_sys.get(),
            "keep_title": self.v_keep_title.get(),
            "naver": self.v_naver.get(),
            "instagram": self.v_ig.get(),
            "threads": self.v_th.get(),
            "naver_len": self.len_entry.get().strip() or "5500",
            "title_sync": self.v_title_sync.get(),
            "mix_format": self.v_mix_format.get(),
            "image_dir": self.img_dir_var.get().strip(),
            "img_count": self.img_cnt_entry.get().strip() or "0",
            "image_links": [e.get().strip() for e in self.link_entries],
            "mutate_rgb": self.v_mutate.get(),
            "auto_publish": self.v_autopub.get(),
            "workers": self.workers_menu.get(),
        }

    def select_category(self, name: str):
        c = next((x for x in self.categories if x["name"] == name), self.categories[0])
        self.current_cat = c["name"]
        self.cat_menu.set(c["name"])
        self.prompt_box.delete("1.0", "end")
        self.prompt_box.insert("1.0", c.get("prompt", ""))
        self.main_kw_entry.delete(0, "end")
        self.main_kw_entry.insert(0, c.get("main_kw", ""))
        self.title_cnt_entry.delete(0, "end")
        self.title_cnt_entry.insert(0, str(c.get("title_count", "10")))
        self.stage1_prompt = c.get("stage1_prompt") or ai_writer.DEFAULT_STAGE1_PROMPT
        self.stage2_prompt = c.get("stage2_prompt") or ai_writer.DEFAULT_STAGE2_PROMPT
        self.forbidden_words = c.get("forbidden_words", self.DEFAULT_FORBIDDEN)
        self.v_region_prefix.set(bool(c.get("use_region_prefix", True)))
        regs = c.get("regions")
        self.region_list = [str(r).strip() for r in regs if str(r).strip()] if regs else list(ai_writer.DEFAULT_REGIONS)
        self.custom_longtails = [str(s).strip() for s in (c.get("custom_longtails") or []) if str(s).strip()]
        self.used_suffixes = [str(s).strip() for s in (c.get("used_suffixes") or []) if str(s).strip()]
        self.used_titles = [str(s).strip() for s in (c.get("used_titles") or []) if str(s).strip()]
        self._refresh_suffix_btn()
        self.v_custom_sys.set(bool(c.get("custom_sys", True)))
        self.v_keep_title.set(bool(c.get("keep_title", False)))
        self.v_naver.set(bool(c.get("naver", True)))
        self.v_ig.set(bool(c.get("instagram", False)))
        self.v_th.set(bool(c.get("threads", False)))
        self.len_entry.delete(0, "end")
        self.len_entry.insert(0, str(c.get("naver_len", "5500")))
        self.v_title_sync.set(bool(c.get("title_sync", True)))
        self.v_mix_format.set(bool(c.get("mix_format", True)))
        self.img_dir_var.set(c.get("image_dir", ""))
        self.img_cnt_entry.delete(0, "end")
        self.img_cnt_entry.insert(0, str(c.get("img_count", "7")))
        raw_links = c.get("image_links", [])
        if isinstance(raw_links, str):
            raw_links = raw_links.splitlines()
        for i, ent in enumerate(self.link_entries):
            ent.delete(0, "end")
            if i < len(raw_links) and raw_links[i]:
                ent.insert(0, str(raw_links[i]).strip())
        self.v_mutate.set(bool(c.get("mutate_rgb", True)))
        self.v_autopub.set(bool(c.get("auto_publish", False)))
        w = str(c.get("workers", "5"))
        self.workers_menu.set(w if w in ("3", "5", "8", "10") else "5")

    def save_category(self, quiet: bool = False):
        data = self._collect_form(self.current_cat)
        for i, c in enumerate(self.categories):
            if c["name"] == self.current_cat:
                self.categories[i] = data
                break
        else:
            self.categories.append(data)
        self._write_categories()
        if not quiet:
            self.app.status(f"카테고리 '{self.current_cat}' 저장됨")

    def new_category(self):
        dlg = ctk.CTkInputDialog(text="새 카테고리 이름 (예: 맛집 후기, 제품 리뷰)", title="새 카테고리")
        name = dlg.get_input()
        if not name or not name.strip():
            return
        name = name.strip()
        if any(c["name"] == name for c in self.categories):
            showerror("카테고리", f"이미 있는 카테고리입니다: {name}")
            return
        self.categories.append(self._collect_form(name))
        self._write_categories()
        self.cat_menu.configure(values=[c["name"] for c in self.categories])
        self.select_category(name)
        self.app.status(f"카테고리 '{name}' 추가됨")

    def delete_category(self):
        if len(self.categories) <= 1:
            showinfo("카테고리", "최소 1개의 카테고리는 남아 있어야 합니다.")
            return
        if not yesno("카테고리 삭제", f"'{self.current_cat}' 카테고리를 삭제할까요?"):
            return
        self.categories = [c for c in self.categories if c["name"] != self.current_cat]
        self._write_categories()
        self.cat_menu.configure(values=[c["name"] for c in self.categories])
        self.select_category(self.categories[0]["name"])
        self.app.status("카테고리를 삭제했습니다")

    def _refresh_suffix_btn(self):
        kw_tag = f" · 직접키워드 {len(self.custom_longtails)}" if self.custom_longtails else ""
        self.title_cfg_btn.configure(
            text=f"롱테일 설정{kw_tag} · 기존제목 {len(self.used_titles)} · 뒷말 {len(self.used_suffixes)}")

    def edit_title_settings(self):
        dlg = ctk.CTkToplevel(self)
        dlg.title("롱테일 제목 설정 · 키워드 목록 · 기존 뒷말")
        dlg.geometry("740x680")
        dlg.transient(self.winfo_toplevel())
        dlg.after(100, dlg.grab_set)

        frow = ctk.CTkFrame(dlg, fg_color="transparent")
        frow.pack(fill="x", padx=16, pady=(12, 6))
        ctk.CTkLabel(frow, text="금지어 (쉼표 구분)", font=FONT).pack(side="left")
        forb_entry = ctk.CTkEntry(frow, font=FONT)
        forb_entry.pack(side="left", fill="x", expand=True, padx=(8, 0))
        forb_entry.insert(0, self.forbidden_words)

        rrow = ctk.CTkFrame(dlg, fg_color="transparent")
        rrow.pack(fill="x", padx=16, pady=(0, 6))
        ctk.CTkLabel(rrow, text="지역명 목록 (쉼표 구분)", font=FONT).pack(side="left")
        reg_entry = ctk.CTkEntry(rrow, font=FONT)
        reg_entry.pack(side="left", fill="x", expand=True, padx=(8, 0))
        reg_entry.insert(0, ", ".join(self.region_list))

        ctk.CTkLabel(dlg, font=FONT, anchor="w",
                     text="직접 입력 롱테일 키워드 목록 (선택 · 한 줄에 1개 — 비워 두면 1단계 AI가 자동 생성)").pack(
            fill="x", padx=16, pady=(2, 2))
        ck_box = ctk.CTkTextbox(dlg, height=95, font=FONT, wrap="word")
        ck_box.pack(fill="x", padx=16, pady=(0, 6))
        if self.custom_longtails:
            ck_box.insert("1.0", "\n".join(self.custom_longtails))

        ctk.CTkLabel(dlg, font=FONT, anchor="w",
                     text="1단계 프롬프트 — 세부 롱테일 키워드 생성 ({메인키워드}, {개수}, {금지어}, {기존제목})").pack(
            fill="x", padx=16, pady=(2, 2))
        s1_box = ctk.CTkTextbox(dlg, height=120, font=FONT, wrap="word")
        s1_box.pack(fill="x", padx=16, pady=(0, 6))
        s1_box.insert("1.0", self.stage1_prompt)

        ctk.CTkLabel(dlg, font=FONT, anchor="w",
                     text="2단계 프롬프트 — 뒷말 생성 ({키워드목록}, {기존뒷말}, {금지어})").pack(
            fill="x", padx=16, pady=(2, 2))
        s2_box = ctk.CTkTextbox(dlg, height=130, font=FONT, wrap="word")
        s2_box.pack(fill="x", padx=16, pady=(0, 6))
        s2_box.insert("1.0", self.stage2_prompt)

        bar = ctk.CTkFrame(dlg, fg_color="transparent")
        bar.pack(side="bottom", fill="x", padx=16, pady=(6, 12))

        ctk.CTkLabel(dlg, font=FONT, anchor="w",
                     text="이미 발행한 전체 제목 · 뒷말 이력 (content 폴더를 지워도 유지되며, 유사 제목 자동 회피)").pack(
            fill="x", padx=16, pady=(2, 2))
        hist = ctk.CTkFrame(dlg, fg_color="transparent")
        hist.pack(fill="both", expand=True, padx=16, pady=(0, 4))
        hist.grid_columnconfigure(0, weight=1)
        hist.grid_columnconfigure(1, weight=1)
        hist.grid_rowconfigure(0, weight=1)
        tt_box = ctk.CTkTextbox(hist, height=90, font=FONT, wrap="word")
        tt_box.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        sx_box = ctk.CTkTextbox(hist, height=90, font=FONT, wrap="word")
        sx_box.grid(row=0, column=1, sticky="nsew")
        if self.used_titles:
            tt_box.insert("1.0", "\n".join(self.used_titles))
        if self.used_suffixes:
            sx_box.insert("1.0", "\n".join(self.used_suffixes))

        def save_dlg():
            self.forbidden_words = forb_entry.get().strip()
            regs = [r.strip() for r in reg_entry.get().split(",") if r.strip()]
            self.region_list = regs or list(ai_writer.DEFAULT_REGIONS)
            self.custom_longtails = [l.strip() for l in ck_box.get("1.0", "end-1c").splitlines() if l.strip()]
            self.stage1_prompt = s1_box.get("1.0", "end-1c").strip() or ai_writer.DEFAULT_STAGE1_PROMPT
            self.stage2_prompt = s2_box.get("1.0", "end-1c").strip() or ai_writer.DEFAULT_STAGE2_PROMPT
            self.used_titles = [l.strip() for l in tt_box.get("1.0", "end-1c").splitlines() if l.strip()]
            self.used_suffixes = [l.strip() for l in sx_box.get("1.0", "end-1c").splitlines() if l.strip()]
            self._refresh_suffix_btn()
            self.save_category(quiet=True)
            dlg.destroy()

        def reset_prompt():
            s1_box.delete("1.0", "end")
            s1_box.insert("1.0", ai_writer.DEFAULT_STAGE1_PROMPT)
            s2_box.delete("1.0", "end")
            s2_box.insert("1.0", ai_writer.DEFAULT_STAGE2_PROMPT)

        def clear_suffixes():
            if yesno("초기화", "기존 제목·뒷말 이력을 모두 비울까요?", parent=dlg):
                tt_box.delete("1.0", "end")
                sx_box.delete("1.0", "end")

        ctk.CTkButton(bar, text="저장", width=80, font=FONT, fg_color="#2e8b57", command=save_dlg).pack(side="left")
        ctk.CTkButton(bar, text="기본 프롬프트 복원", width=140, font=FONT, command=reset_prompt).pack(side="left", padx=8)
        ctk.CTkButton(bar, text="기존 뒷말 비우기", width=120, font=FONT, fg_color="#c0392b",
                      hover_color="#992d22", command=clear_suffixes).pack(side="left")
        ctk.CTkButton(bar, text="닫기", width=70, font=FONT, command=dlg.destroy).pack(side="right")

    def generate_titles(self):
        if self.title_busy or self.running:
            return
        main_kw = self.main_kw_entry.get().strip()
        if not main_kw and not self.custom_longtails:
            showerror("메인키워드", "메인키워드를 입력하거나 롱테일 설정에 키워드 목록을 넣으세요.")
            return
        try:
            cnt = int(self.title_cnt_entry.get().strip() or "10")
            if cnt <= 0:
                raise ValueError
        except ValueError:
            showerror("생성 개수", "생성 개수는 1 이상의 숫자로 입력하세요.")
            return

        self.save_category(quiet=True)
        forb = [w.strip() for w in self.forbidden_words.split(",") if w.strip()]
        self.title_busy = True
        self.gen_titles_btn.configure(state="disabled", text="2단계 생성 중…")
        self.st_lbl.configure(text=f"롱테일 제목 {cnt}개 2단계 생성 + 필터링 중…")

        def worker():
            try:
                items = ai_writer.generate_longtail_titles(
                    main_kw=main_kw,
                    count=cnt,
                    forbidden=forb,
                    used_suffixes=self.used_suffixes,
                    used_titles=self.used_titles,
                    custom_longtails=self.custom_longtails,
                    stage1_prompt=self.stage1_prompt,
                    stage2_prompt=self.stage2_prompt,
                    use_region_prefix=self.v_region_prefix.get(),
                    regions=self.region_list,
                )
                self.tq.put(("ok", items))
            except Exception as e:
                self.tq.put(("err", str(e)))

        threading.Thread(target=worker, daemon=True).start()
        self.after(150, self._poll_titles)

    def _poll_titles(self):
        try:
            kind, val = self.tq.get_nowait()
        except queue.Empty:
            self.after(150, self._poll_titles)
            return
        self.title_busy = False
        self.gen_titles_btn.configure(state="normal", text="✨ 롱테일 제목 생성")
        if kind == "err":
            self.st_lbl.configure(text="❌ 제목 생성 실패")
            showerror("제목 생성 실패", val)
            return
        if not val:
            self.st_lbl.configure(text="⚠ 조건을 통과한 제목이 없습니다")
            return
        for item in val:
            self.last_suffix_map[item["full"]] = item["suffix"]
            self.last_kw_map[item["full"]] = item["kw"]
        cur = self.topics_box.get("1.0", "end-1c").strip()
        new_block = "\n".join(item["full"] for item in val)
        self.topics_box.delete("1.0", "end")
        self.topics_box.insert("1.0", f"{cur}\n{new_block}" if cur else new_block)
        self.v_keep_title.set(True)
        self.st_lbl.configure(text=f"✅ 롱테일 제목 {len(val)}개 생성 완료 (금지어/중복 필터 적용)")

    def _pick_img_dir(self):
        d = filedialog.askdirectory(title="랜덤 이미지 폴더 선택")
        if d:
            self.img_dir_var.set(d)

    def start_batch(self):
        import random
        from concurrent.futures import ThreadPoolExecutor, as_completed
        from pathlib import Path

        if self.running:
            return
        plats = [p for p, v in (("naver", self.v_naver), ("instagram", self.v_ig), ("threads", self.v_th)) if v.get()]
        if not plats:
            showerror("일괄 생성", "플랫폼을 하나 이상 선택하세요.")
            return
        lines = [l.strip() for l in self.topics_box.get("1.0", "end-1c").splitlines() if l.strip()]
        if not lines:
            showerror("일괄 생성", "주제 목록에 한 줄 이상 입력하세요.")
            return
        try:
            n_len = int(self.len_entry.get().strip() or "5500")
            img_cnt = int(self.img_cnt_entry.get().strip() or "0")
            if n_len <= 0 or img_cnt < 0:
                raise ValueError
        except ValueError:
            showerror("입력 오류", "분량과 사진 장수는 올바른 숫자로 입력하세요.")
            return

        img_dir = self.img_dir_var.get().strip()
        img_pool = []
        if img_dir:
            p = Path(img_dir)
            if not p.is_dir():
                showerror("폴더 오류", f"이미지 폴더가 없습니다:\n{img_dir}")
                return
            img_pool = sorted(
                (f for f in p.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXT),
                key=lambda f: [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", f.name)],
            )
            if not img_pool and img_cnt > 0:
                showerror("이미지 없음", f"선택한 폴더에 이미지(jpg/png/webp)가 없습니다:\n{img_dir}")
                return

        accounts = load_accounts()
        auto_pub = self.v_autopub.get()
        do_enq = self.v_enq.get() or auto_pub
        acc_name = self.acc_menu.get()
        if do_enq and (not accounts or acc_name == "(계정 없음)"):
            showerror("계정 없음", "대기열에 등록할 계정이 config.yaml 에 없습니다.")
            return

        self.save_category(quiet=True)
        cat_prompt = self.prompt_box.get("1.0", "end-1c").strip()
        main_kw = self.main_kw_entry.get().strip()
        custom_only = self.v_custom_sys.get()
        keep_title = self.v_keep_title.get()
        title_sync = self.v_title_sync.get()
        mix_format = self.v_mix_format.get()
        image_links = [e.get().strip() for e in self.link_entries]
        mutate_rgb = self.v_mutate.get()
        max_w = int(self.workers_menu.get())

        self.running = True
        self.run_btn.configure(state="disabled", text="생성 중…")
        self.st_lbl.configure(text=f"[{self.current_cat}] {len(lines)}건 병렬 생성 중…")
        self.log.delete("1.0", "end")

        def make_folder_name(line: str, idx: int) -> str:
            clean = re.sub(r'[\\/:*?"<>|]+', " ", line).strip().lstrip("_.")
            base = (clean[:36].strip() or f"post_{idx}")
            name, k = base, 2
            while topics.name_error(name) is not None:
                name = f"{base}_{k}"
                k += 1
            return name

        def worker():
            ai_cfg = ai_writer.load_ai_config()
            total = len(lines)
            ok_cnt = fail_cnt = 0
            io_lock = threading.Lock()
            tone = None if (custom_only and cat_prompt) else ai_writer.load_tones()[0]

            def run_one(idx, line):
                with io_lock:
                    folder = make_folder_name(line, idx)
                    topics.create_topic(folder)
                picked_names = []
                if img_pool and img_cnt > 0:
                    chosen = img_pool[:img_cnt]
                    picked_names = topics.add_media(folder, chosen)
                    if mutate_rgb:
                        mdir = topics.topic_dir(folder) / "media"
                        for name in picked_names:
                            image_mutator.mutate_image(mdir / name)

                BODY_FORMATS = [
                    "사건 상황·사례 분석형: 구체적인 적발 경위와 현실적인 사례를 중심으로 쟁점과 대응 흐름을 풀어쓰세요.",
                    "자주 묻는 질문 Q&A형: 독자가 가장 궁금해할 질문 5~6개를 소제목으로 잡고 실무 기준으로 명쾌하게 답변하세요.",
                    "단계별 타임라인형: 적발 직후 → 경찰 조사 → 행정심판/이의신청 등 시간 순서대로 해야 할 절차를 정리하세요.",
                    "체크리스트·비교형: 유리·불리 요소, 준비 서류 체크리스트, 선택 기준 비교표 형태로 알기 쉽게 정리하세요.",
                ]
                if title_sync:
                    raw_kw = self.last_kw_map.get(line) or line
                    # 첫 단어(예: '대전음주운전' 또는 '대전에서')는 지역명이 섞여 있으므로 본문 키워드에서는 제외하고
                    # 실제 내용 쟁점 키워드만 추출한다.
                    words = list(dict.fromkeys(w for w in raw_kw.split() if len(w) >= 2))
                    first_w = words[0] if words else ""
                    clean_first = main_kw if (main_kw and main_kw in first_w) else ""
                    detail_list = ([clean_first] if clean_first else []) + words[1:6]
                    detail_kws = ", ".join(dict.fromkeys(w for w in detail_list if w))
                    post_keywords = detail_kws
                else:
                    first_w, detail_kws, post_keywords = "", "", ""

                sync_parts = [
                    "- 본문에는 제목 문장 전체나 띄어쓰기 없는 '지역명+키워드'(예: 대전음주운전, 강남음주운전)를 그대로 복사해 넣지 마세요.",
                    "- 본문은 일반 '음주운전' 사안으로 자연스럽게 설명하고, 지역명은 억지로 넣지 마세요(필요 시 문맥상 1회만 'OO 지역'처럼 띄어 써서 가볍게 언급).",
                ]
                if title_sync and detail_kws:
                    sync_parts.append(
                        f"- 본문 소단락은 세부 쟁점({detail_kws})에 맞춰 5~6개 단락으로 자연스럽게 전개하세요."
                    )
                if mix_format:
                    sync_parts.append(f"- 이번 글의 전개 포맷: {BODY_FORMATS[(idx - 1) % len(BODY_FORMATS)]}")
                sync_guide = "\n" + "\n".join(sync_parts)
                title_prompt = (
                    f"# 고정 제목\n{line}\n\ntitle 에는 위 고정 제목을 그대로 넣고, 위 제목에 맞는 본문을 작성하세요.{sync_guide}"
                    if keep_title else
                    f"# 제목 프롬프트\n{line}\n\n위 제목 프롬프트를 바탕으로 제목(title)을 작성하고, 그 제목에 맞는 본문을 작성하세요.{sync_guide}"
                )
                if custom_only and cat_prompt:
                    req_prompt, sys_override = title_prompt, cat_prompt
                else:
                    req_prompt = title_prompt if not cat_prompt else f"{title_prompt}\n\n# 본문 지시사항\n{cat_prompt}"
                    sys_override = ""

                res = ai_writer.generate(
                    topic=folder, prompt=req_prompt, tone=tone, platforms=plats,
                    naver_chars=n_len, ig_chars=300, threads_chars=300,
                    keywords=post_keywords, use_images=False,
                    ai_cfg=ai_cfg, mode="predict", custom_system=sys_override,
                )
                if "naver" in plats:
                    naver_body = res["naver_body"]
                    if picked_names:
                        naver_body = ai_writer.inject_images_evenly(naver_body, picked_names, links=image_links)
                    topics.write_text(folder, "naver", naver_body)
                if "instagram" in plats:
                    topics.write_text(folder, "instagram", res["instagram_caption"])
                if "threads" in plats:
                    topics.write_text(folder, "threads", res["threads_post"])
                meta = topics.read_meta(folder)
                final_title = line if keep_title else (res["title"] or line)
                meta["title"] = final_title
                meta["ai"] = {
                    "prompt": line, "category": self.current_cat,
                    "naver_len": str(n_len), "ig_len": "300", "th_len": "300", "keywords": post_keywords,
                }
                topics.write_meta(folder, meta)
                suffix = self.last_suffix_map.get(final_title)
                if not suffix and main_kw and final_title.startswith(main_kw):
                    suffix = final_title[len(main_kw):].strip()
                with io_lock:
                    changed = False
                    if final_title and final_title not in self.used_titles:
                        self.used_titles.append(final_title)
                        changed = True
                    if suffix and suffix not in self.used_suffixes:
                        self.used_suffixes.append(suffix)
                        changed = True
                    if changed:
                        for c in self.categories:
                            if c["name"] == self.current_cat:
                                c["used_titles"] = list(self.used_titles)
                                c["used_suffixes"] = list(self.used_suffixes)
                                break
                        self._write_categories()
                enq_msg = ""
                if do_enq and acc_name and acc_name != "(계정 없음)":
                    enq_plats = [p for p in plats if p in ("naver", "threads")]
                    if "instagram" in plats and picked_names:
                        enq_plats.append("instagram")
                    if enq_plats:
                        with io_lock:
                            msgs = enqueue.add_to_queue(folder, acc_name, enq_plats, meta["title"], False)
                        enq_msg = " · " + "/".join(msgs)
                    if "instagram" in plats and not picked_names:
                        enq_msg += " (인스타는 미디어 추가 후 등록)"
                img_tag = f" [사진 {len(picked_names)}장]" if picked_names else ""
                return folder, res["title"], img_tag + enq_msg

            with ThreadPoolExecutor(max_workers=max_w) as ex:
                futs = {ex.submit(run_one, i, l): (i, l) for i, l in enumerate(lines, 1)}
                for fut in as_completed(futs):
                    i, l = futs[fut]
                    try:
                        folder, title, extra = fut.result()
                        ok_cnt += 1
                        self.q.put(("log", f"[{ok_cnt + fail_cnt}/{total}] ✅ {folder} | {title}{extra}\n"))
                    except Exception as e:
                        fail_cnt += 1
                        self.q.put(("log", f"[{ok_cnt + fail_cnt}/{total}] ❌ {l[:30]}: {e}\n"))
            self.q.put(("done", (ok_cnt, fail_cnt)))

        threading.Thread(target=worker, daemon=True).start()
        self.after(150, self._poll_batch)

    def _poll_batch(self):
        while True:
            try:
                kind, val = self.q.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self.log.insert("end", val)
                self.log.see("end")
            elif kind == "done":
                ok_c, fail_c = val
                self.running = False
                self.run_btn.configure(state="normal", text="⚡ 일괄 생성 시작")
                self.st_lbl.configure(text=f"완료: 성공 {ok_c}건 / 실패 {fail_c}건")
                self.app.refresh_topics()
                self.app.queue_tab.refresh()
                self._refresh_suffix_btn()
                if self.v_autopub.get() and ok_c > 0 and self.v_naver.get():
                    rt = self.app.run_tab
                    rt.dry.set(False)
                    rt.only.set("네이버")
                    self.app.tabs.set("실행")
                    rt.start(confirm=False)
                return
        self.after(150, self._poll_batch)


# ---------------------------------------------------------------- 대기열
class QueueTab(ctk.CTkFrame):
    COLS = [("account", "계정", 70), ("platform", "플랫폼", 80), ("title", "제목", 200),
            ("body_file", "글 파일", 280), ("media", "미디어", 80), ("status", "상태", 80)]

    def __init__(self, master, app):
        super().__init__(master, fg_color="transparent")
        self.app = app
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 6))
        for text, cmd, kw in (("새로고침", self.refresh, {}), ("▲", lambda: self.move(-1), {"width": 40}),
                              ("▼", lambda: self.move(1), {"width": 40}),
                              ("대기(pending)로 되돌리기", lambda: self.set_status("pending"), {}),
                              ("완료(done)로 변경", lambda: self.set_status("done"), {"fg_color": "#2e8b57", "hover_color": "#236b43"}),
                              ("선택 삭제", self.delete, {"fg_color": "#c0392b", "hover_color": "#992d22"})):
            ctk.CTkButton(bar, text=text, command=cmd, font=FONT, **kw).pack(side="left", padx=(0, 6))
        ctk.CTkLabel(bar, text="위에서 아래 순서로 게시됩니다", font=FONT, text_color="#666").pack(side="right")
        wrap = ctk.CTkFrame(self)
        wrap.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(wrap, columns=[c[0] for c in self.COLS], show="headings", selectmode="extended")
        for key, label, w in self.COLS:
            self.tree.heading(key, text=label)
            self.tree.column(key, width=w, anchor="w")
        for st, color in STATUS_COLOR.items():
            self.tree.tag_configure(st, foreground=color)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.rows, self.fields = [], list(queue_store.FIELDS)
        self.refresh()

    def refresh(self):
        self.rows, self.fields = queue_store.load()
        self.tree.delete(*self.tree.get_children())
        for i, r in enumerate(self.rows):
            media = f"{len(r['media'].split('|'))}개" if r.get("media") else ""
            vals = (r.get("account", ""), r.get("platform", ""), r.get("title", ""),
                    r.get("body_file", ""), media, r.get("status", ""))
            self.tree.insert("", "end", iid=str(i), values=vals, tags=(r.get("status", ""),))

    def _selected(self) -> list[int]:
        return sorted(int(i) for i in self.tree.selection())

    def _commit(self, select=None):
        queue_store.save(self.rows, self.fields)
        self.refresh()
        if select:
            self.tree.selection_set([str(i) for i in select])

    def set_status(self, status: str):
        sel = self._selected()
        for i in sel:
            self.rows[i]["status"] = status
        if sel:
            self._commit(sel)

    def delete(self):
        sel = self._selected()
        if sel and yesno("삭제", f"선택한 {len(sel)}건을 대기열에서 삭제할까요?"):
            self.rows = [r for i, r in enumerate(self.rows) if i not in sel]
            self._commit()

    def move(self, delta):
        sel = self._selected()
        if not sel:
            return
        order = sel if delta < 0 else sel[::-1]
        out = list(sel)
        for i in order:
            j = i + delta
            if 0 <= j < len(self.rows) and j not in out:
                self.rows[i], self.rows[j] = self.rows[j], self.rows[i]
                out[out.index(i)] = j
        self._commit(out)


# ---------------------------------------------------------------- 실행
class RunTab(ctk.CTkFrame):
    def __init__(self, master, app):
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.proc = None
        self.q = queue.Queue()
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 8))
        self.dry = tk.BooleanVar(value=True)
        self.force = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(bar, text="dry-run (게시 직전까지만)", variable=self.dry, font=FONT).pack(side="left")
        ctk.CTkCheckBox(bar, text="한도·시간대 무시(--force)", variable=self.force, font=FONT).pack(side="left", padx=14)
        self.only_map = {"네이버": "naver", "인스타그램": "instagram", "스레드": "threads"}
        self.only = ctk.CTkOptionMenu(bar, values=["전체", *self.only_map], width=110, font=FONT)
        self.only.pack(side="left")
        self.stop_btn = ctk.CTkButton(bar, text="중지", width=70, font=FONT, state="disabled",
                                      fg_color="#c0392b", hover_color="#992d22", command=self.stop)
        self.stop_btn.pack(side="right")
        self.run_btn = ctk.CTkButton(bar, text="실행", width=80, font=FONT, command=self.start)
        self.run_btn.pack(side="right", padx=8)

        # 임시저장함 일괄 예약 발행 바
        import datetime as dt
        sbar = ctk.CTkFrame(self, fg_color="transparent")
        sbar.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(sbar, text="임시저장함 일괄 예약:", font=("맑은 고딕", 12, "bold")).pack(side="left")
        accounts = load_accounts()
        self.sched_acc = ctk.CTkOptionMenu(sbar, values=accounts or ["(계정 없음)"], width=90, font=FONT)
        self.sched_acc.pack(side="left", padx=(6, 8))
        now = dt.datetime.now() + dt.timedelta(hours=1)
        self.sched_date = ctk.CTkEntry(sbar, width=105, font=FONT)
        self.sched_date.insert(0, now.strftime("%Y-%m-%d"))
        self.sched_date.pack(side="left")
        self.sched_hour = ctk.CTkOptionMenu(sbar, values=[f"{h:02d}" for h in range(24)], width=65, font=FONT)
        self.sched_hour.set(f"{now.hour:02d}")
        self.sched_hour.pack(side="left", padx=(4, 2))
        ctk.CTkLabel(sbar, text="시", font=FONT).pack(side="left")
        self.sched_min = ctk.CTkOptionMenu(sbar, values=["00", "10", "20", "30", "40", "50"], width=65, font=FONT)
        self.sched_min.set("00")
        self.sched_min.pack(side="left", padx=(4, 2))
        ctk.CTkLabel(sbar, text="분  최대", font=FONT).pack(side="left")
        self.sched_max = ctk.CTkEntry(sbar, width=48, font=FONT)
        self.sched_max.insert(0, "0")
        self.sched_max.pack(side="left", padx=(4, 2))
        ctk.CTkLabel(sbar, text="건(0=전체)", font=FONT).pack(side="left", padx=(0, 8))
        self.sched_private = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(sbar, text="비공개", variable=self.sched_private, font=FONT, width=68).pack(side="left", padx=(0, 8))
        self.sched_btn = ctk.CTkButton(sbar, text="📅 임시저장함 일괄 예약", width=165, font=FONT,
                                       fg_color="#1f6aa5", command=self.start_schedule_drafts)
        self.sched_btn.pack(side="left")
        self.log = ctk.CTkTextbox(self, font=("Consolas", 12), wrap="word")
        self.log.pack(fill="both", expand=True)
        self.log.insert("end", "대기열(pending)을 위에서부터 순서대로 처리합니다.\n"
                               "처음에는 dry-run 으로 확인하세요. 실제 실행은 인스타·스레드가 바로 게시됩니다 (네이버는 임시저장).\n\n")

    def _log(self, text):
        self.log.insert("end", text)
        self.log.see("end")

    def start(self, confirm: bool = True):
        if self.proc:
            return
        self.app.editor.save(quiet=True)  # main.py 는 디스크의 파일을 읽으므로, 화면의 최신 글을 먼저 저장한다
        dry = self.dry.get()
        if confirm and not dry and not yesno(
                "실제 실행","dry-run 이 아닙니다.\n대기열의 글이 실제로 게시됩니다 (인스타·스레드는 바로 공개 게시).\n\n계속할까요?"):
            return
        cmd = [sys.executable, "-u", "main.py"]
        if dry:
            cmd.append("--dry-run")
        if self.force.get():
            cmd.append("--force")
        sel = self.only.get()
        if sel != "전체":
            cmd += ["--only", self.only_map[sel]]
        self._log(f"\n$ {' '.join(cmd[1:])}\n")
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        self.proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.run_btn.configure(state="disabled")
        self.sched_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
        self.after(150, self._poll)

    def start_schedule_drafts(self):
        if self.proc:
            return
        acc = self.sched_acc.get()
        if not acc or acc == "(계정 없음)":
            showerror("계정 없음", "config.yaml 에 accounts 를 설정하세요.")
            return
        dt_str = f"{self.sched_date.get().strip()} {self.sched_hour.get()}:{self.sched_min.get()}"
        try:
            max_n = int(self.sched_max.get().strip() or "0")
        except ValueError:
            showerror("입력 오류", "최대 건수는 숫자로 입력하세요.")
            return
        dry = self.dry.get()
        priv = self.sched_private.get()
        vis = "비공개" if priv else "기본 공개"
        if not dry and not yesno(
                "임시저장함 일괄 예약",
                f"계정 '{acc}' 의 네이버 임시저장함 글들을\n[{dt_str}] ({vis}) 으로 일괄 예약 발행합니다.\n\n계속할까요?"):
            return
        cmd = [sys.executable, "-u", "main.py", "--schedule-drafts", acc, "--schedule-at", dt_str, "--max-drafts", str(max_n)]
        if priv:
            cmd.append("--private")
        if dry:
            cmd.append("--dry-run")
        self._log(f"\n$ {' '.join(cmd[1:])}\n")
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        self.proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.run_btn.configure(state="disabled")
        self.sched_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
        self.after(150, self._poll)

    def _reader(self, proc):
        for raw in iter(proc.stdout.readline, b""):
            self.q.put(raw.decode("utf-8", errors="replace"))
        proc.wait()
        self.q.put(None)

    def _poll(self):
        done = False
        while True:
            try:
                item = self.q.get_nowait()
            except queue.Empty:
                break
            if item is None:
                done = True
            else:
                self._log(item)
        if done:
            code = self.proc.returncode if self.proc else None
            self._log(f"\n[종료] 종료코드 {code}\n")
            self.proc = None
            self.run_btn.configure(state="normal")
            self.sched_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")
            self.app.queue_tab.refresh()
        else:
            self.after(150, self._poll)

    def stop(self):
        if self.proc:
            # 브라우저 자식 프로세스까지 함께 종료
            subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self._log("\n[중지 요청]\n")

    def busy(self):
        return self.proc is not None


# ---------------------------------------------------------------- 앱
class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(f"autoblog  -  {ROOT}")  # 설치 폴더가 보이게 한다 (ZIP 푼 폴더 등 엉뚱한 폴더에서 실행했는지 구분)
        self.geometry("1180x760")
        self.minsize(980, 620)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        side = ctk.CTkFrame(self, width=240, corner_radius=0)
        side.grid(row=0, column=0, sticky="nsw")
        side.grid_propagate(False)
        ctk.CTkLabel(side, text="주제", font=("맑은 고딕", 16, "bold")).pack(anchor="w", padx=14, pady=(14, 6))
        ctk.CTkButton(side, text="＋ 새 주제", font=FONT, command=self.new_topic).pack(fill="x", padx=12)
        self.topic_list = ctk.CTkScrollableFrame(side, fg_color="transparent")
        self.topic_list.pack(fill="both", expand=True, padx=4, pady=8)
        ctk.CTkButton(side, text="🔑 로그인 (네이버·인스타·스레드)", font=FONT, fg_color="#555", hover_color="#333",
                      command=self.login_dialog).pack(fill="x", padx=12, pady=(0, 12), side="bottom")

        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=0, column=1, sticky="nsew", padx=14, pady=12)
        self.tabs = ctk.CTkTabview(main)
        self.tabs.pack(fill="both", expand=True)
        for t in ("편집", "일괄 생성", "대기열", "실행"):
            self.tabs.add(t)
        self.editor = Editor(self.tabs.tab("편집"), self)
        self.editor.pack(fill="both", expand=True)
        self.batch_tab = BatchTab(self.tabs.tab("일괄 생성"), self)
        self.batch_tab.pack(fill="both", expand=True)
        self.queue_tab = QueueTab(self.tabs.tab("대기열"), self)
        self.queue_tab.pack(fill="both", expand=True)
        self.run_tab = RunTab(self.tabs.tab("실행"), self)
        self.run_tab.pack(fill="both", expand=True)

        self.status_lbl = ctk.CTkLabel(main, text="", font=FONT, anchor="w", text_color="#555")
        self.status_lbl.pack(fill="x", pady=(6, 0))

        self.current = None
        _ROOT[0] = self
        self.refresh_topics()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(30000, self._autosave_tick)
        names = topics.list_topics()
        if names:  # 시작하자마자 첫 주제를 선택해 둔다 (아무것도 선택 안 된 상태로 버튼을 누르는 실수 방지)
            self.after(100, lambda: self.select_topic(names[0]))

    # ---- 로그인 (터미널 없이) ----
    def login_dialog(self):
        """계정·플랫폼을 고르고 브라우저를 열어 로그인한다. [로그인 완료] 를 누르면 실제로 로그인됐는지 확인한다."""
        accounts = load_accounts()
        if not accounts:
            showerror("계정 없음", "config.yaml 에 accounts 가 없습니다.\n먼저 config.yaml 에 계정(name, blog_id)을 입력하세요.")
            return
        plats = {"네이버": "naver", "인스타그램": "instagram", "스레드": "threads"}
        names = {v: k for k, v in plats.items()}
        dlg = ctk.CTkToplevel(self)
        dlg.title("로그인")
        dlg.geometry("500x470")
        dlg.transient(self)
        dlg.after(100, dlg.grab_set)
        ctk.CTkLabel(dlg, font=FONT, justify="left", wraplength=450, text=(
            "이 PC의 계정별 브라우저에 로그인합니다. 한 번만 하면 유지됩니다.\n\n"
            "1. 계정과 플랫폼을 고르고 [브라우저 열기]\n"
            "2. 열린 브라우저에서 로그인 ('로그인 상태 유지' 체크,\n"
            "    보안 확인이 나오면 끝까지 완료. 스레드는 '인스타 계정으로 계속')\n"
            "3. 로그인된 화면이 보이면 이 창의 [로그인 완료]를 누르세요")).pack(anchor="w", padx=22, pady=(18, 10))
        row = ctk.CTkFrame(dlg, fg_color="transparent")
        row.pack(fill="x", padx=22)
        acc = ctk.CTkOptionMenu(row, values=accounts, width=150, font=FONT)
        acc.pack(side="left")
        plat = ctk.CTkOptionMenu(row, values=list(plats), width=150, font=FONT)
        plat.pack(side="left", padx=10)
        status = ctk.CTkLabel(dlg, text="", font=FONT, wraplength=450, justify="left")
        status.pack(anchor="w", padx=22, pady=14)
        open_btn = ctk.CTkButton(dlg, text="1. 브라우저 열기", font=FONT, height=38)
        open_btn.pack(fill="x", padx=22, pady=4)
        done_btn = ctk.CTkButton(dlg, text="2. 로그인 완료", font=FONT, height=38, state="disabled",
                                 fg_color="#2e8b57", hover_color="#236b43")
        done_btn.pack(fill="x", padx=22, pady=4)
        summary = ctk.CTkLabel(dlg, text="", font=FONT, justify="left", wraplength=450, text_color="#555")
        summary.pack(anchor="w", padx=22, pady=10)

        st = {"proc": None, "results": {}}
        q = queue.Queue()
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}

        def show_summary():
            summary.configure(text="\n".join(f"{'✅' if ok else '❌'} {names[p]}  ({a})" for (a, p), ok in st["results"].items()))

        def do_open():
            if st["proc"]:
                return
            a, p = acc.get(), plats[plat.get()]
            st["cur"] = (a, p)
            st["proc"] = subprocess.Popen([sys.executable, "-u", "main.py", "--login-only", a, "--platform", p], cwd=ROOT,
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                          env=env, creationflags=flags)
            threading.Thread(target=lambda pr=st["proc"]: [None for _ in pr.stdout], daemon=True).start()  # 출력 버퍼 비우기
            open_btn.configure(state="disabled")
            done_btn.configure(state="normal")
            status.configure(text=f"브라우저가 열립니다 (잠시 걸릴 수 있음). {plat.get()}에 '{a}' 계정으로 로그인한 뒤 [로그인 완료]를 누르세요.",
                             text_color="#555")

        def finish():  # 작업 스레드: 로그인 창 종료 → 실제 로그인 여부 확인
            a, p = st["cur"]
            pr = st["proc"]
            try:
                pr.stdin.write(b"\n")
                pr.stdin.flush()
                pr.stdin.close()
            except OSError:
                pass
            try:
                pr.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pr.kill()
            try:
                r = subprocess.run([sys.executable, "-u", "main.py", "--check-login", a, "--platform", p], cwd=ROOT,
                                   capture_output=True, env=env, creationflags=flags, timeout=180)
                ok = r.returncode == 0 and b"LOGGED_IN" in r.stdout and b"NOT_LOGGED_IN" not in r.stdout
                info = "\n".join(l for l in r.stdout.decode("utf-8", errors="replace").splitlines() if l.startswith("[블로그]"))
            except Exception:
                ok, info = False, ""
            q.put(((a, p), ok, info))

        def do_done():
            done_btn.configure(state="disabled")
            status.configure(text="로그인을 확인하는 중입니다 (브라우저가 잠깐 열렸다 닫힙니다)…", text_color="#555")
            threading.Thread(target=finish, daemon=True).start()
            dlg.after(300, poll)

        def poll():
            try:
                key, ok, info = q.get_nowait()
            except queue.Empty:
                dlg.after(300, poll)
                return
            st["proc"] = None
            st["results"][key] = ok
            open_btn.configure(state="normal")
            a, p = key
            status.configure(text=((f"✅ {names[p]} 로그인이 확인되었습니다." + (f"\n{info}" if info else "")) if ok else
                                   f"❌ {names[p]} 로그인이 감지되지 않았습니다. [브라우저 열기]부터 다시 해 보세요."),
                             text_color=("#b9770e" if "주의" in info else "#2e8b57") if ok else "#c0392b")
            show_summary()

        def on_close():
            pr = st["proc"]
            if pr and pr.poll() is None:
                if not yesno("로그인", "로그인 창이 열려 있습니다. 닫으면 취소됩니다.\n닫을까요?", parent=dlg):
                    return
                pr.kill()
            dlg.destroy()

        open_btn.configure(command=do_open)
        done_btn.configure(command=do_done)
        dlg.protocol("WM_DELETE_WINDOW", on_close)

    def _autosave_tick(self):
        """30초마다 변경된 글을 자동 저장한다 (저장 버튼을 잊어도 글이 사라지지 않게)."""
        try:
            if self.editor.autosave():
                import datetime
                self.status(f"자동 저장됨 ({datetime.datetime.now():%H:%M:%S})")
        except Exception:
            pass  # 자동 저장 실패가 앱 동작을 막지 않게 한다 (수동 저장/종료 시 저장은 그대로 동작)
        self.after(30000, self._autosave_tick)

    def report_callback_exception(self, exc, val, tb):
        """버튼 콜백에서 난 예외. pythonw(콘솔 없음)에서는 보이지 않으므로 파일에 남기고 알린다."""
        import datetime
        import traceback
        text = "".join(traceback.format_exception(exc, val, tb))
        try:
            (ROOT / "logs").mkdir(exist_ok=True)
            with (ROOT / "logs" / "gui_error.log").open("a", encoding="utf-8") as f:
                f.write(f"\n=== {datetime.datetime.now():%Y-%m-%d %H:%M:%S} ===\n{text}")
        except OSError:
            pass
        self.status(f"오류가 발생했습니다: {val}  (logs/gui_error.log 참고)")
        try:
            showerror("오류", f"{type(val).__name__}: {val}\n\n자세한 내용: logs/gui_error.log")
        except Exception:
            pass

    def status(self, text):
        self.status_lbl.configure(text=text)

    def refresh_topics(self):
        for w in self.topic_list.winfo_children():
            w.destroy()
        names = topics.list_topics()
        if not names:
            ctk.CTkLabel(self.topic_list, text="주제가 없습니다.\n'＋ 새 주제' 를 누르세요.", font=FONT,
                         text_color="#888").pack(pady=20)
        for n in names:
            nv = "●" if topics.is_written(n, "naver") else "○"
            ig = "●" if topics.is_written(n, "instagram") else "○"
            th = "●" if topics.is_written(n, "threads") else "○"
            sel = n == self.current
            ctk.CTkButton(self.topic_list, text=f"{n}\n네이버 {nv}  인스타 {ig}  스레드 {th}", font=FONT, anchor="w",
                          fg_color="#1f6aa5" if sel else "transparent", text_color="white" if sel else "#222",
                          hover_color="#d0d9e3", command=lambda x=n: self.select_topic(x)).pack(fill="x", pady=2)

    def select_topic(self, name):
        if self.current and self.current != name:
            self.editor.save(quiet=True)
        self.current = name
        self.editor.load(name)
        self.refresh_topics()
        self.tabs.set("편집")

    def new_topic(self):
        dlg = ctk.CTkInputDialog(text="새 주제 이름 (폴더 이름이 됩니다)", title="새 주제")
        name = dlg.get_input()
        if name is None:
            return
        try:
            topics.create_topic(name.strip())
        except ValueError as e:
            showerror("새 주제", str(e))
            return
        self.select_topic(name.strip())

    def on_close(self):
        if self.run_tab.busy() and not yesno("종료", "실행 중입니다. 종료하면 작업이 중단됩니다.\n종료할까요?"):
            return
        if self.run_tab.busy():
            self.run_tab.stop()
        try:
            self.editor.save(quiet=True)
        except Exception:
            pass
        self.destroy()


if __name__ == "__main__":
    os.chdir(ROOT)
    App().mainloop()
