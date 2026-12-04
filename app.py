from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import queue
import sqlite3
import threading
import tkinter as tk
from tkinter import messagebox, ttk
import json

from PIL import Image, ImageDraw, ImageTk
import requests

from database import clear_db, removeUserGame, get_connection, markAchievementCompleted, populateDatabaseForPlayer

DB_PATH = Path(__file__).with_name("steam_library.db")
ICON_URL = "https://media.steampowered.com/steamcommunity/public/images/apps/{}/{}.jpg"
DELETE_WIDTH = 24  # width in pixels of the red X button in each row


def make_row_image(icon=None):
    """Draw the delete button, with the game's icon (if any) to its right."""
    image = Image.new("RGBA", (DELETE_WIDTH + 40, 32), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((2, 6, 21, 25), fill=(200, 50, 50, 255))
    draw.line((7, 11, 16, 20), fill="white", width=2)
    draw.line((16, 11, 7, 20), fill="white", width=2)
    if icon is not None:
        image.paste(icon, (DELETE_WIDTH + 8, 0))
    return image

def load_games(steam_id: int) -> list[dict]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT g.app_id, g.image_icon, g.title, ul.playtime, ul.comp_percent
        FROM user_library ul
        JOIN game g ON g.app_id = ul.app_id
        WHERE ul.steam_id = ?
        ORDER BY ul.playtime DESC
    """, (steam_id,)).fetchall()
    conn.close()
    return [dict(row) for row in rows]

MAX_QUERY_ROWS = 500


def run_query(sql: str) -> tuple[list[str], list[tuple]]:
    """Run one SQL statement on a read-only connection."""
    conn = sqlite3.connect(f"{DB_PATH.resolve().as_uri()}?mode=ro", uri=True)
    try:
        cursor = conn.execute(sql)
        columns = [d[0] for d in cursor.description or []]
        return columns, cursor.fetchmany(MAX_QUERY_ROWS)
    finally:
        conn.close()


def update_completion(steam_id: int, app_id: int):
    """Recalculate, save and return a game's completion percentage."""
    conn = get_connection()
    try:
        with conn:
            percent = conn.execute("""
                SELECT ROUND(100.0 * SUM(unlocked) / COUNT(*), 2)
                FROM user_achievements
                WHERE steam_id = ? AND app_id = ?
            """, (steam_id, app_id)).fetchone()[0]
            conn.execute(
                "UPDATE user_library SET comp_percent = ? WHERE steam_id = ? AND app_id = ?",
                (percent, steam_id, app_id),
            )
    finally:
        conn.close()
    return percent


# ---------------------------------------------------------------- Tkinter (window)
class LoginFrame(ttk.Frame):
    def __init__(self, root, on_success):
        super().__init__(root, padding=20)
        self.on_success = on_success
        self.results = queue.Queue()

        ttk.Label(self, text="SteamID64:").pack()
        self.entry = ttk.Entry(self, width=30)
        self.entry.pack(pady=6)

        self.button = ttk.Button(self, text="Load library", command=self.on_click)
        self.button.pack()

        self.clear_button = ttk.Button(self, text="Clear database", command=self.on_clear)
        self.clear_button.pack(pady=(6, 0))

        self.status = ttk.Label(self)
        self.status.pack(pady=6)

        self.entry.bind("<Return>", lambda event: self.button.invoke())

    def on_clear(self):
        if not messagebox.askyesno(
            "Clear database",
            "Delete all stored data for every user? This can't be undone.",
            icon="warning",
            default="no",
        ):
            return
        try:
            conn = get_connection()
            try:
                clear_db(conn)
            finally:
                conn.close()
        except sqlite3.Error as e:
            self.status.config(text=f"Couldn't clear the database: {e}")
        else:
            self.status.config(text="Database cleared.")

    def on_click(self):
        text = self.entry.get().strip()
        if not (len(text) == 17 and text.isascii() and text.isdigit()):
            self.status.config(text="Enter a 17-digit SteamID64.")
            return

        self.button.state(["disabled"])  # prevents a second sync
        self.clear_button.state(["disabled"])  # no clearing during a sync
        self.status.config(text="Syncing... this can take several minutes.")
        threading.Thread(target=self.sync, args=(int(text),), daemon=True).start()
        self.after(100, self.check_result, int(text))

    def sync(self, steam_id):
        """Background thread: no widget calls here."""
        try:
            self.results.put(populateDatabaseForPlayer(steam_id))
        except Exception as e:
            print("Sync failed:", type(e).__name__)
            self.results.put(False)

    def check_result(self, steam_id):
        """Main thread: waits for the sync to finish."""
        if self.results.empty():
            self.after(100, self.check_result, steam_id)
        elif self.results.get():
            self.on_success(steam_id)
        else:
            self.button.state(["!disabled"])
            self.clear_button.state(["!disabled"])
            self.status.config(text="Couldn't load that library. Is the profile public?")

class LibraryWindow:
    
    def __init__(self, root: tk.Tk, steam_id: int, on_back):
        self.root = root
        self.steam_id = steam_id
        self.games = load_games(steam_id)
        self.icons = {}  # keeps references so Tkinter doesn't discard images
        self.downloads = queue.Queue()
        self.blank_image = ImageTk.PhotoImage(make_row_image())  # until an icon loads

        root.title("My Steam Library")
        root.geometry("700x500")

        # Everything goes inside one frame, so it can all be removed at once
        self.frame = ttk.Frame(root)
        self.frame.pack(fill="both", expand=True)

        top = ttk.Frame(self.frame, padding=8)
        top.pack(fill="x")

        def go_back():
            self.close()
            on_back()

        ttk.Button(top, text="Back", command=go_back).pack(side="left", padx=(0, 10))
        ttk.Label(top, text="Search:").pack(side="left")
        self.search = tk.StringVar()
        self.search.trace_add("write", lambda *_: self.show_games())
        entry = ttk.Entry(top, textvariable=self.search, width=40)
        entry.pack(side="left", padx=6)
        entry.focus()
        ttk.Button(top, text="SQL query", command=self.open_query_window).pack(side="left")
        self.count = ttk.Label(top)
        self.count.pack(side="right")

        ttk.Style().configure("Treeview", rowheight=36)
        body = ttk.Frame(self.frame)
        body.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(body, columns=("title", "hours", "achievements"))
        self.tree.heading("#0", text="Icon")
        self.tree.column("#0", width=100, stretch=False)
        self.tree.heading("title", text="Game")
        self.tree.column("title", width=380)
        self.tree.heading("hours", text="Hours")
        self.tree.column("hours", width=90, anchor="e")
        self.tree.heading("achievements", text="Achievements")
        self.tree.column("achievements", width=110, anchor="e")
        scrollbar = ttk.Scrollbar(body, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)

        self.tree.bind("<ButtonRelease-1>", self.on_row_click)

        self.show_games()

        # Download icons in the background so the window stays responsive
        self.pool = ThreadPoolExecutor(max_workers=8)
        for game in self.games:
            if game["image_icon"]:
                self.pool.submit(self.download_icon, game["app_id"], game["image_icon"])
        self.add_downloaded_icons()


    def close(self):
        """Stop background work and remove the library from the window."""
        self.root.after_cancel(self.after_id)
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.frame.destroy()

    def show_games(self):
        query = self.search.get().strip().lower()
        self.tree.delete(*self.tree.get_children())
        for game in self.games:
            title = game["title"] or ""
            if query not in title.lower():
                continue
            percent = game["comp_percent"]
            self.tree.insert(
                "", "end", iid=str(game["app_id"]),
                values=(
                    title,
                    f"{(game['playtime'] or 0) / 60:.1f}",
                    "-" if percent is None else f"{percent}%",
                ),
                image=self.icons.get(game["app_id"], self.blank_image),
            )
        self.count.config(text=f"{len(self.tree.get_children())} games")

    def open_query_window(self):
        popup = tk.Toplevel(self.frame)
        popup.title("SQL query (read-only)")
        popup.geometry("800x500")

        box = tk.Text(popup, height=6, font=("Consolas", 11))
        box.pack(fill="x", padx=10, pady=(10, 6))
        box.insert("1.0", "SELECT title, app_type, developer FROM game LIMIT 20;")
        box.focus()

        bar = ttk.Frame(popup)
        bar.pack(fill="x", padx=10)
        status = ttk.Label(popup, wraplength=770, padding=(10, 4))

        body = ttk.Frame(popup)
        table = ttk.Treeview(body, show="headings")
        y_scroll = ttk.Scrollbar(body, orient="vertical", command=table.yview)
        x_scroll = ttk.Scrollbar(body, orient="horizontal", command=table.xview)
        table.configure(yscrollcommand=y_scroll.set, xscrollcommand=x_scroll.set)

        def run(event=None):
            table.delete(*table.get_children())
            table["columns"] = ()
            try:
                columns, rows = run_query(box.get("1.0", "end").strip())
            except (sqlite3.Error, sqlite3.Warning) as e:
                status.config(text=f"Error: {e}")
                return "break"
            ids = [f"c{i}" for i in range(len(columns))]  # safe even if names repeat
            table["columns"] = ids
            for column_id, name in zip(ids, columns):
                table.heading(column_id, text=name)
                table.column(column_id, width=150, stretch=False)
            for row in rows:
                table.insert("", "end", values=["NULL" if v is None else v for v in row])
            limit = " (limit reached)" if len(rows) == MAX_QUERY_ROWS else ""
            status.config(text=f"{len(rows)} rows{limit}")
            return "break"  # stops Ctrl+Enter from adding a new line

        ttk.Button(bar, text="Run (Ctrl+Enter)", command=run).pack(side="left")
        box.bind("<Control-Return>", run)

        status.pack(fill="x")
        body.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        y_scroll.pack(side="right", fill="y")
        x_scroll.pack(side="bottom", fill="x")
        table.pack(side="left", fill="both", expand=True)

    def on_row_click(self, event):
        """Delete if the red X was clicked, otherwise show the game's details."""
        app_id = self.tree.identify_row(event.y)
        if not app_id:  # clicked a heading or empty space
            return

        def on_image(x):
            return "image" in str(self.tree.identify_element(x, event.y))

        if on_image(event.x):
            left = event.x  # walk left to find where the image starts
            while left > 0 and on_image(left - 1):
                left -= 1
            if event.x - left < DELETE_WIDTH:
                game = next(g for g in self.games if g["app_id"] == int(app_id))
                self.on_delete(game["app_id"], game["title"])
                return

        self.show_details(app_id)

    def show_details(self, app_id):
        """Open a window with everything stored about a game."""
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        game = conn.execute("""
            SELECT g.*, ul.playtime, ul.playtime_2weeks, ul.comp_percent, ul.last_played
            FROM user_library ul
            JOIN game g ON g.app_id = ul.app_id
            WHERE ul.steam_id = ? AND ul.app_id = ?
        """, (self.steam_id, int(app_id))).fetchone()
        achievements = conn.execute("""
            SELECT a.achievement_id, a.name, a.description, ua.unlocked, ua.unlock_time
            FROM user_achievements ua
            JOIN achievement a
              ON a.app_id = ua.app_id AND a.achievement_id = ua.achievement_id
            WHERE ua.steam_id = ? AND ua.app_id = ?
            ORDER BY ua.unlocked DESC, a.name
        """, (self.steam_id, int(app_id))).fetchall()
        conn.close()
        if game is None:
            return

        popup = tk.Toplevel(self.frame)  # closes along with the library
        popup.title(game["title"])
        popup.geometry("800x550")

        percent = game["comp_percent"]
        details = [
            ("App ID", game["app_id"]),
            ("Type", game["app_type"]),
            ("Developer", game["developer"]),
            ("Publisher", game["publisher"]),
            ("Release date", game["release_date"]),
            ("Tags", ", ".join(json.loads(game["tags"] or "[]"))),
            ("Hours played", f"{(game['playtime'] or 0) / 60:.1f}"),
            ("Hours, last 2 weeks", f"{(game['playtime_2weeks'] or 0) / 60:.1f}"),
            ("Last played (UTC)", (game["last_played"] or "")[:10]),
            ("Completion", None if percent is None else f"{percent}%"),
        ]

        info = ttk.Frame(popup, padding=10)
        info.pack(fill="x")
        value_labels = {}
        for row, (label, value) in enumerate(details):
            ttk.Label(info, text=f"{label}:").grid(row=row, column=0, sticky="nw", padx=(0, 10))
            value_labels[label] = ttk.Label(info, text="-" if value in (None, "") else value,
                                            wraplength=600)
            value_labels[label].grid(row=row, column=1, sticky="w")

        if not achievements:
            ttk.Label(popup, text="No achievements stored for this game.", padding=10).pack()
            return

        body = ttk.Frame(popup, padding=(10, 0, 10, 10))
        body.pack(fill="both", expand=True)
        table = ttk.Treeview(body, columns=("name", "description", "unlocked"), show="headings")
        for column, heading, width in (("name", "Achievement", 200),
                                       ("description", "Description", 440),
                                       ("unlocked", "Unlocked", 100)):
            table.heading(column, text=heading)
            table.column(column, width=width)
        def checkbox(unlocked, unlock_time):
            return f"\u2611 {(unlock_time or '')[:10]}" if unlocked else "\u2610"

        # Row ID -> [achievement ID, is it unlocked]
        state = {}
        for a in achievements:
            row_id = table.insert("", "end", values=(
                a["name"], a["description"] or "", checkbox(a["unlocked"], a["unlock_time"])))
            state[row_id] = [a["achievement_id"], bool(a["unlocked"])]

        def mark_complete(event):
            row_id = table.identify_row(event.y)
            # "#3" is the Unlocked column
            if not row_id or table.identify_column(event.x) != "#3":
                return
            achievement_id, unlocked = state[row_id]
            if unlocked:  # already complete; there's no function to undo it
                return
            try:
                markAchievementCompleted(self.steam_id, int(app_id), achievement_id)
                percent = update_completion(self.steam_id, int(app_id))
            except sqlite3.Error as e:
                messagebox.showerror("Save failed", str(e), parent=popup)
                return
            state[row_id][1] = True
            today = datetime.now(timezone.utc).isoformat()
            table.set(row_id, "unlocked", checkbox(True, today))

            # Update the percentage here and on the search page
            text = "-" if percent is None else f"{percent}%"
            value_labels["Completion"].config(text=text)
            for g in self.games:
                if g["app_id"] == int(app_id):
                    g["comp_percent"] = percent
            if self.tree.exists(str(app_id)):
                self.tree.set(str(app_id), "achievements", text)

        table.bind("<ButtonRelease-1>", mark_complete)
        scrollbar = ttk.Scrollbar(body, command=table.yview)
        table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        table.pack(side="left", fill="both", expand=True)

    def on_delete(self, app_id, title):
        """Delete a game from the database, then remove its row."""
        if not messagebox.askyesno(
            "Delete game",
            f"Delete {title} from the database?",
            icon="warning",
            default="no",
            parent=self.frame,
        ):
            return
        try:
            removeUserGame(self.steam_id, app_id)
        except sqlite3.Error as e:
            messagebox.showerror("Delete failed", str(e), parent=self.frame)
            return
        self.games = [g for g in self.games if g["app_id"] != app_id]
        self.show_games()

    def download_icon(self, app_id, icon_hash):
        """Runs in a background thread: no Tkinter calls in here."""
        try:
            resp = requests.get(ICON_URL.format(app_id, icon_hash), timeout=10)
            resp.raise_for_status()
            image = Image.open(BytesIO(resp.content)).convert("RGB").resize((32, 32))
            self.downloads.put((app_id, image))
        except (requests.RequestException, OSError):
            pass  # leave this game without an icon

    def add_downloaded_icons(self):
        """Runs on the main thread, checking for finished downloads."""
        while not self.downloads.empty():
            app_id, image = self.downloads.get()
            self.icons[app_id] = ImageTk.PhotoImage(make_row_image(image))
            # A row can be missing if the search has filtered it out
            if self.tree.exists(str(app_id)):
                self.tree.item(str(app_id), image=self.icons[app_id])
        self.after_id = self.root.after(100, self.add_downloaded_icons)


if __name__ == "__main__":
    root = tk.Tk()

    def show_login():
        root.title("Steam Library Login")

        def show_library(steam_id):
            login.destroy()
            LibraryWindow(root, steam_id, on_back=show_login)

        login = LoginFrame(root, show_library)
        login.pack()
        login.entry.focus()

    root.geometry("700x500")
    show_login()
    root.mainloop()