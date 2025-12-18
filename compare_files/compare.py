# pyinstaller --windowed --name "ExcelComparator"
# --collect-all pandas --collect-all pyxlsb
# --collect-all tkinterdnd2
#--hidden-import openpyxl  ./compare.py
#
#  -*- coding: utf-8 -*-
import threading
from pathlib import Path

import pandas as pd
import tkinter as tk
from tkinter import filedialog, messagebox
from tkinter import ttk

# Optional drag & drop
try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    DND_AVAILABLE = True
except ImportError:
    DND_AVAILABLE = False


SHEET_A_DEFAULT = "Sheet1"  # dans ton .xlsx
SHEET_B_DEFAULT = "DATA"    # dans ton .xlsb (souvent "DATA" en majuscule)


def excel_engine_for(path: str | Path):
    path = Path(path)
    return "pyxlsb" if path.suffix.lower() == ".xlsb" else None


def find_sheet_case_insensitive(xl: pd.ExcelFile, wanted: str) -> str:
    wanted_norm = wanted.strip().lower()
    for s in xl.sheet_names:
        if s.strip().lower() == wanted_norm:
            return s
    raise ValueError(f"Onglet '{wanted}' introuvable. Onglets disponibles: {xl.sheet_names}")


def read_headers(path: str, wanted_sheet: str) -> list[str]:
    p = Path(path)
    engine = excel_engine_for(p)
    xl = pd.ExcelFile(p, engine=engine)
    sheet = find_sheet_case_insensitive(xl, wanted_sheet)
    # nrows=0 => uniquement les colonnes
    df = xl.parse(sheet, dtype=str, nrows=0)
    return list(df.columns)


def read_sheet_df(path: str, wanted_sheet: str) -> pd.DataFrame:
    p = Path(path)
    engine = excel_engine_for(p)
    xl = pd.ExcelFile(p, engine=engine)
    sheet = find_sheet_case_insensitive(xl, wanted_sheet)
    return xl.parse(sheet, dtype=str)


def normalize_series(s: pd.Series) -> pd.Series:
    return s.fillna("").astype(str).map(lambda x: x.strip())


def compare_by_key(df_a: pd.DataFrame, df_b: pd.DataFrame, key_col: str):
    """
    Compare keys in both directions.
    Returns (matches_df, missing_in_b_df, missing_in_a_df)
    Each includes Excel row positions.
    If duplicates exist for the key, we keep ALL occurrences with their own row positions.
    """
    if key_col not in df_a.columns:
        raise ValueError(f"Colonne clé '{key_col}' absente dans le fichier A.")
    if key_col not in df_b.columns:
        raise ValueError(f"Colonne clé '{key_col}' absente dans le fichier B.")

    # Add Excel row positions
    a = df_a.copy().reset_index().rename(columns={"index": "_idx_a"})
    b = df_b.copy().reset_index().rename(columns={"index": "_idx_b"})
    a["excel_row_a"] = a["_idx_a"] + 2
    b["excel_row_b"] = b["_idx_b"] + 2

    # Normalize key
    a["_key"] = normalize_series(a[key_col])
    b["_key"] = normalize_series(b[key_col])

    # Drop empty keys (optional, but usually desired)
    a_nonempty = a[a["_key"] != ""].copy()
    b_nonempty = b[b["_key"] != ""].copy()

    # For matching: many-to-many allowed. We'll create a mapping of rows in B per key.
    # We'll also create a "first row in B" to "report" one position quickly.
    b_first = (
        b_nonempty.groupby("_key", as_index=False)["excel_row_b"]
        .min()
        .rename(columns={"excel_row_b": "found_row_in_b"})
    )

    # Mark A rows found in B (at least one occurrence)
    a_marked = a_nonempty.merge(b_first, on="_key", how="left")
    found_in_b = a_marked[a_marked["found_row_in_b"].notna()].copy()
    missing_in_b = a_marked[a_marked["found_row_in_b"].isna()].copy()

    # Now the other direction: keys in B missing in A
    a_keys = set(a_nonempty["_key"].unique())
    b_missing_mask = ~b_nonempty["_key"].isin(a_keys)
    missing_in_a = b_nonempty[b_missing_mask].copy()

    # Matches report: keys present in both, include A row + one B row (first occurrence)
    matches = found_in_b.copy()

    # Output shaping
    matches.insert(0, "status", "PRESENT_IN_B")
    missing_in_b.insert(0, "status", "MISSING_IN_B")
    missing_in_a.insert(0, "status", "MISSING_IN_A")

    # Columns order (keep A columns in outputs; for missing_in_a keep B columns)
    a_cols = [c for c in a.columns if c not in ("_idx_a", "_key")]
    b_cols = [c for c in b.columns if c not in ("_idx_b", "_key")]

    # For A-based sheets
    a_base = ["status", key_col, "excel_row_a", "found_row_in_b"]
    a_order = [c for c in a_base if c in matches.columns] + [c for c in a_cols if c not in a_base]

    # For B-based missing
    b_base = ["status", key_col, "excel_row_b"]
    b_order = [c for c in b_base if c in missing_in_a.columns] + [c for c in b_cols if c not in b_base]

    matches = matches[a_order].sort_values("excel_row_a")
    missing_in_b = missing_in_b[a_order].sort_values("excel_row_a")
    missing_in_a = missing_in_a[b_order].sort_values("excel_row_b")

    return matches, missing_in_b, missing_in_a


def save_report(out_file: str, matches: pd.DataFrame, missing_in_b: pd.DataFrame, missing_in_a: pd.DataFrame):
    with pd.ExcelWriter(out_file, engine="openpyxl") as writer:
        matches.to_excel(writer, index=False, sheet_name="Matches")
        missing_in_b.to_excel(writer, index=False, sheet_name="Missing_in_B")
        missing_in_a.to_excel(writer, index=False, sheet_name="Missing_in_A")


class AppBase(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Comparaison Excel (2 sens) — lignes manquantes")
        self.geometry("820x520")
        self.resizable(False, False)

        self.file_a = None
        self.file_b = None

        self.sheet_a_var = tk.StringVar(value=SHEET_A_DEFAULT)
        self.sheet_b_var = tk.StringVar(value=SHEET_B_DEFAULT)

        self.key_var = tk.StringVar(value="")
        self.common_cols = []

        self._build_ui()

    def _build_ui(self):
        pad = 12

        tk.Label(
            self,
            text="Comparer 2 fichiers Excel dans les 2 sens (présent dans A mais pas B, et inversement)\n"
                 "Choisis une colonne clé commune (ex: Tracking Number)",
            font=("Arial", 12, "bold"),
            justify="left"
        ).pack(anchor="w", padx=pad, pady=(pad, 8))

        # File zones
        container = tk.Frame(self)
        container.pack(fill="x", padx=pad)

        self.zone_a = self._make_zone(container, "Fichier A", self.pick_a)
        self.zone_a.grid(row=0, column=0, padx=(0, 10), pady=8, sticky="nsew")

        self.zone_b = self._make_zone(container, "Fichier B", self.pick_b)
        self.zone_b.grid(row=0, column=1, padx=(10, 0), pady=8, sticky="nsew")

        container.grid_columnconfigure(0, weight=1)
        container.grid_columnconfigure(1, weight=1)

        # Sheets + key
        form = tk.LabelFrame(self, text="Paramètres", padx=10, pady=10)
        form.pack(fill="x", padx=pad, pady=(8, 0))

        tk.Label(form, text="Onglet A :").grid(row=0, column=0, sticky="w")
        tk.Entry(form, textvariable=self.sheet_a_var, width=18).grid(row=0, column=1, sticky="w", padx=(8, 20))

        tk.Label(form, text="Onglet B :").grid(row=0, column=2, sticky="w")
        tk.Entry(form, textvariable=self.sheet_b_var, width=18).grid(row=0, column=3, sticky="w", padx=(8, 20))

        tk.Button(form, text="Charger colonnes communes", command=self.load_common_columns).grid(
            row=0, column=4, sticky="w"
        )

        tk.Label(form, text="Colonne clé :").grid(row=1, column=0, sticky="w", pady=(10, 0))
        self.key_combo = ttk.Combobox(form, textvariable=self.key_var, width=40, state="readonly", values=[])
        self.key_combo.grid(row=1, column=1, columnspan=3, sticky="w", padx=(8, 0), pady=(10, 0))

        # Actions
        actions = tk.Frame(self)
        actions.pack(fill="x", padx=pad, pady=(14, 0))

        self.btn_run = tk.Button(actions, text="Comparer & Exporter", width=20, height=2, command=self.run)
        self.btn_run.pack(side="left")

        self.btn_reset = tk.Button(actions, text="Réinitialiser", width=14, command=self.reset)
        self.btn_reset.pack(side="left", padx=10)

        self.progress = ttk.Progressbar(self, orient="horizontal", mode="determinate", length=780)
        self.progress.pack(padx=pad, pady=(14, 0))
        self.progress["value"] = 0

        self.status = tk.Label(self, text="", fg="blue", wraplength=780, justify="left")
        self.status.pack(anchor="w", padx=pad, pady=(10, 0))

        if not DND_AVAILABLE:
            self.status.config(text="(Info) Drag & drop indisponible : installe 'tkinterdnd2' pour l'activer.")

    def _make_zone(self, parent, title, browse_cmd):
        frame = tk.LabelFrame(parent, text=title, padx=10, pady=10)
        frame.config(width=390, height=160)
        frame.grid_propagate(False)

        lbl = tk.Label(frame, text="Aucun fichier sélectionné", wraplength=350, justify="left")
        lbl.grid(row=0, column=0, columnspan=2, sticky="w")

        btn = tk.Button(frame, text="Parcourir…", width=14, command=browse_cmd)
        btn.grid(row=1, column=0, sticky="w", pady=(12, 0))

        hint = tk.Label(frame, text="(ou glisse-dépose ici)", fg="gray")
        hint.grid(row=1, column=1, sticky="w", padx=(10, 0), pady=(12, 0))

        frame._file_label = lbl
        return frame

    def set_progress(self, value, text=None):
        self.progress["value"] = value
        if text is not None:
            self.status.config(text=text)
        self.update_idletasks()

    def lock_ui(self, locked: bool):
        state = "disabled" if locked else "normal"
        self.btn_run.configure(state=state)
        self.btn_reset.configure(state=state)

    def set_file(self, which, path):
        path = str(Path(path))
        if which == "A":
            self.file_a = path
            self.zone_a._file_label.config(text=path)
        else:
            self.file_b = path
            self.zone_b._file_label.config(text=path)
        self.progress["value"] = 0

    def pick_a(self):
        path = filedialog.askopenfilename(
            title="Choisir le fichier A",
            filetypes=[("Excel", "*.xlsb *.xlsx *.xls"), ("Tous les fichiers", "*.*")]
        )
        if path:
            self.set_file("A", path)

    def pick_b(self):
        path = filedialog.askopenfilename(
            title="Choisir le fichier B",
            filetypes=[("Excel", "*.xlsb *.xlsx *.xls"), ("Tous les fichiers", "*.*")]
        )
        if path:
            self.set_file("B", path)

    def reset(self):
        self.file_a = None
        self.file_b = None
        self.zone_a._file_label.config(text="Aucun fichier sélectionné")
        self.zone_b._file_label.config(text="Aucun fichier sélectionné")
        self.key_var.set("")
        self.key_combo["values"] = []
        self.common_cols = []
        self.progress["value"] = 0
        self.status.config(text="Réinitialisé.")

    def load_common_columns(self):
        if not self.file_a or not self.file_b:
            messagebox.showerror("Erreur", "Sélectionne les deux fichiers (A et B) d’abord.")
            return

        sheet_a = self.sheet_a_var.get().strip() or SHEET_A_DEFAULT
        sheet_b = self.sheet_b_var.get().strip() or SHEET_B_DEFAULT

        try:
            self.set_progress(10, "Lecture des en-têtes (colonnes)...")
            cols_a = read_headers(self.file_a, sheet_a)
            self.set_progress(40, "Lecture des en-têtes (colonnes) du second fichier...")
            cols_b = read_headers(self.file_b, sheet_b)

            common = [c for c in cols_a if c in cols_b]
            if not common:
                raise ValueError("Aucune colonne commune trouvée entre les deux onglets.")

            self.common_cols = common
            self.key_combo["values"] = common
            # pré-sélection automatique (si on trouve une colonne “tracking”)
            guess = next((c for c in common if "tracking" in c.lower()), common[0])
            self.key_var.set(guess)

            self.set_progress(100, f"{len(common)} colonne(s) commune(s) chargée(s). Choisis la clé.")
        except Exception as e:
            self.set_progress(0, "")
            messagebox.showerror("Erreur", str(e))

    def run(self):
        if not self.file_a or not self.file_b:
            messagebox.showerror("Erreur", "Sélectionne les deux fichiers (A et B).")
            return

        if not self.common_cols:
            messagebox.showerror("Erreur", "Clique d’abord sur 'Charger colonnes communes'.")
            return

        key_col = self.key_var.get().strip()
        if not key_col:
            messagebox.showerror("Erreur", "Choisis une colonne clé.")
            return

        out_path = filedialog.asksaveasfilename(
            title="Enregistrer le rapport",
            defaultextension=".xlsx",
            filetypes=[("Excel", "*.xlsx")]
        )
        if not out_path:
            self.status.config(text="Sauvegarde annulée.")
            return

        sheet_a = self.sheet_a_var.get().strip() or SHEET_A_DEFAULT
        sheet_b = self.sheet_b_var.get().strip() or SHEET_B_DEFAULT

        self.lock_ui(True)
        self.progress["value"] = 0

        def worker():
            try:
                self.after(0, lambda: self.set_progress(10, f"Lecture A ({sheet_a})..."))
                df_a = read_sheet_df(self.file_a, sheet_a)

                self.after(0, lambda: self.set_progress(35, f"Lecture B ({sheet_b})..."))
                df_b = read_sheet_df(self.file_b, sheet_b)

                self.after(0, lambda: self.set_progress(65, f"Comparaison dans les 2 sens sur la clé: {key_col}..."))
                matches, missing_in_b, missing_in_a = compare_by_key(df_a, df_b, key_col)

                self.after(0, lambda: self.set_progress(85, "Écriture du rapport..."))
                save_report(out_path, matches, missing_in_b, missing_in_a)

                self.after(0, lambda: self.set_progress(100, "Terminé ✅"))
                self.after(0, lambda: messagebox.showinfo(
                    "Terminé",
                    f"Rapport généré :\n{out_path}\n\n"
                    f"Matches : {len(matches)}\n"
                    f"Missing_in_B : {len(missing_in_b)}\n"
                    f"Missing_in_A : {len(missing_in_a)}"
                ))
                self.after(0, lambda: self.status.config(text=f"OK — Rapport enregistré : {out_path}"))

            except Exception as e:
                self.after(0, lambda: messagebox.showerror("Erreur", str(e)))
                self.after(0, lambda: self.status.config(text="Erreur pendant le traitement."))
                self.after(0, lambda: self.progress.configure(value=0))
            finally:
                self.after(0, lambda: self.lock_ui(False))

        threading.Thread(target=worker, daemon=True).start()


class AppDnD(AppBase, TkinterDnD.Tk if DND_AVAILABLE else tk.Tk):
    def __init__(self):
        super().__init__()
        if DND_AVAILABLE:
            self._enable_dnd()

    def _enable_dnd(self):
        self.zone_a.drop_target_register(DND_FILES)
        self.zone_b.drop_target_register(DND_FILES)

        self.zone_a.dnd_bind("<<Drop>>", lambda e: self._on_drop(e, "A"))
        self.zone_b.dnd_bind("<<Drop>>", lambda e: self._on_drop(e, "B"))

        self.zone_a.dnd_bind("<<DragEnter>>", lambda e: self.zone_a.config(highlightthickness=2, highlightbackground="gray"))
        self.zone_b.dnd_bind("<<DragEnter>>", lambda e: self.zone_b.config(highlightthickness=2, highlightbackground="gray"))
        self.zone_a.dnd_bind("<<DragLeave>>", lambda e: self.zone_a.config(highlightthickness=0))
        self.zone_b.dnd_bind("<<DragLeave>>", lambda e: self.zone_b.config(highlightthickness=0))

    def _on_drop(self, event, which):
        paths = self.tk.splitlist(event.data)
        if not paths:
            return
        self.set_file(which, paths[0])
        if which == "A":
            self.zone_a.config(highlightthickness=0)
        else:
            self.zone_b.config(highlightthickness=0)


if __name__ == "__main__":
    app = AppDnD()
    app.mainloop()
