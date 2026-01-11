"""
app.py — Gestion de magasins vélo (CSV) + édition Tkinter + filtres + Seaborn + carte interactive Folium

UI demandé :
- Ligne 1 (haut) : Charger / Sauvegarder / Sauvegarder sous… + Recherche + Type + Reset filtres
- Ligne 2 (juste dessous) : Graph (Seaborn) + Géocoder (rapide) + Carte interactive

Fonctions :
- Charge un CSV (colonnes attendues : Name, Type, Address)
- Ajoute/maintient : Contacté, Flyer distribué, Lat, Lon
- Table editable :
  - Double-clic sur Contacté / Flyer distribué => toggle Oui/Non
  - Double-clic sur Name / Type / Address => édition inline (Entrée = valider, Échap = annuler)
- Filtres : recherche + type
- Sauvegarde CSV
- Graph Seaborn (count par Type)
- Géocodage rapide (API IGN data.geopf.fr) + cache local
- Carte interactive Folium (HTML) qui s’ouvre dans le navigateur

Dépendances :
pip install pandas requests folium seaborn matplotlib
"""

import os
import time
import webbrowser
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import pandas as pd
import requests

import folium
from folium.plugins import MarkerCluster

import seaborn as sns
import matplotlib.pyplot as plt


# -------------------- Config --------------------
IGN_GEOCODE_API = "https://data.geopf.fr/geocodage/search/"
CACHE_FILE = "geocache.csv"  # Address,Lat,Lon
DEFAULT_MAX_RPS = 15         # tu peux monter (ex: 40) si tu veux

YES_VALUES = {"oui", "yes", "true", "1", "y", "x"}
NO_VALUES = {"non", "no", "false", "0", "n", ""}


def normalize_bool_str(v) -> str:
    s = str(v).strip().lower()
    if s in YES_VALUES:
        return "Oui"
    if s in NO_VALUES:
        return "Non"
    return "Non"


def safe_str(v) -> str:
    return "" if pd.isna(v) else str(v)


class BikeShopApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Bike Shops - Prospection")
        self.geometry("1300x700")

        self.csv_path = None
        self.df = pd.DataFrame(columns=["Name", "Type", "Address", "Contacté", "Flyer distribué", "Lat", "Lon"])
        self.filtered_df = self.df.copy()

        # Inline editor state
        self._edit_entry = None
        self._edit_info = None  # (row_id, col_index, col_name)

        self.cols = ("Name", "Type", "Address", "Contacté", "Flyer distribué")

        self._build_ui()

    # ---------- UI ----------
    def _build_ui(self):
        top = ttk.Frame(self, padding=10)
        top.pack(fill="x")

        # ---- Ligne 1 : charge/save + filtres ----
        row1 = ttk.Frame(top)
        row1.pack(fill="x")

        ttk.Button(row1, text="Charger CSV", command=self.load_csv).pack(side="left")
        ttk.Button(row1, text="Sauvegarder", command=self.save_csv).pack(side="left", padx=6)
        ttk.Button(row1, text="Sauvegarder sous…", command=self.save_csv_as).pack(side="left")

        ttk.Separator(row1, orient="vertical").pack(side="left", fill="y", padx=10)

        ttk.Label(row1, text="Rechercher:").pack(side="left")
        self.search_var = tk.StringVar()
        ent_search = ttk.Entry(row1, textvariable=self.search_var, width=35)
        ent_search.pack(side="left", padx=6)
        ent_search.bind("<KeyRelease>", lambda e: self.apply_filters())

        ttk.Label(row1, text="Type:").pack(side="left")
        self.type_var = tk.StringVar(value="Tous")
        self.type_combo = ttk.Combobox(row1, textvariable=self.type_var, values=["Tous"], state="readonly", width=25)
        self.type_combo.pack(side="left", padx=6)
        self.type_combo.bind("<<ComboboxSelected>>", lambda e: self.apply_filters())

        ttk.Button(row1, text="Reset filtres", command=self.reset_filters).pack(side="left", padx=6)

        # ---- Ligne 2 : boutons after reset filters ----
        row2 = ttk.Frame(top)
        row2.pack(fill="x", pady=(8, 0))

        ttk.Button(row2, text="Graph (Seaborn)", command=self.plot_seaborn).pack(side="left")
        ttk.Button(row2, text="Géocoder (rapide)", command=self.geocode_current).pack(side="left", padx=6)
        ttk.Button(row2, text="Carte interactive", command=self.open_map).pack(side="left")

        # ---- Table ----
        table_frame = ttk.Frame(self, padding=(10, 0, 10, 10))
        table_frame.pack(fill="both", expand=True)

        self.tree = ttk.Treeview(table_frame, columns=self.cols, show="headings", height=22)
        for c in self.cols:
            self.tree.heading(c, text=c)

        self.tree.column("Name", width=300, anchor="w")
        self.tree.column("Type", width=200, anchor="w")
        self.tree.column("Address", width=600, anchor="w")
        self.tree.column("Contacté", width=90, anchor="center")
        self.tree.column("Flyer distribué", width=120, anchor="center")

        vsb = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(table_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscroll=vsb.set, xscroll=hsb.set)

        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        # Double-clic => toggle bool ou édition
        self.tree.bind("<Double-1>", self.on_double_click)

        # ---- Status + progress ----
        bottom = ttk.Frame(self, padding=(10, 0, 10, 10))
        bottom.pack(fill="x")

        self.status_var = tk.StringVar(value="Aucun fichier chargé.")
        ttk.Label(bottom, textvariable=self.status_var).pack(side="left")

        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress = ttk.Progressbar(bottom, variable=self.progress_var, maximum=100)
        self.progress.pack(side="right", fill="x", expand=True, padx=10)

    # ---------- CSV ----------
    def ensure_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        for col in ["Name", "Type", "Address"]:
            if col not in df.columns:
                df[col] = ""

        if "Contacté" not in df.columns:
            df["Contacté"] = "Non"
        if "Flyer distribué" not in df.columns:
            df["Flyer distribué"] = "Non"

        if "Lat" not in df.columns:
            df["Lat"] = None
        if "Lon" not in df.columns:
            df["Lon"] = None

        df = df[["Name", "Type", "Address", "Contacté", "Flyer distribué", "Lat", "Lon"]].copy()

        df["Name"] = df["Name"].fillna("").astype(str)
        df["Type"] = df["Type"].fillna("").astype(str)
        df["Address"] = df["Address"].fillna("").astype(str)

        df["Contacté"] = df["Contacté"].apply(normalize_bool_str)
        df["Flyer distribué"] = df["Flyer distribué"].apply(normalize_bool_str)

        def to_float_or_none(x):
            if pd.isna(x) or str(x).strip() == "":
                return None
            try:
                return float(x)
            except Exception:
                return None

        df["Lat"] = df["Lat"].apply(to_float_or_none)
        df["Lon"] = df["Lon"].apply(to_float_or_none)
        return df

    def load_csv(self):
        path = filedialog.askopenfilename(
            title="Choisir un fichier CSV",
            filetypes=[("CSV", "*.csv"), ("Tous les fichiers", "*.*")]
        )
        if not path:
            return

        try:
            df = pd.read_csv(path)
        except Exception as e:
            messagebox.showerror("Erreur", f"Impossible de lire le CSV:\n{e}")
            return

        df = self.ensure_columns(df)

        self.csv_path = path
        self.df = df
        self.filtered_df = df.copy()

        types = sorted([t for t in df["Type"].unique() if str(t).strip()])
        self.type_combo["values"] = ["Tous"] + types
        self.type_var.set("Tous")
        self.search_var.set("")

        self.refresh_table(self.filtered_df)
        self.status_var.set(f"Chargé: {path} — {len(self.df)} lignes.")

    def save_csv(self):
        if self.df.empty:
            messagebox.showinfo("Info", "Rien à sauvegarder.")
            return
        if not self.csv_path:
            self.save_csv_as()
            return

        try:
            self.df.to_csv(self.csv_path, index=False)
        except Exception as e:
            messagebox.showerror("Erreur", f"Impossible de sauvegarder:\n{e}")
            return

        self.status_var.set(f"Sauvegardé: {self.csv_path}")

    def save_csv_as(self):
        if self.df.empty:
            messagebox.showinfo("Info", "Rien à sauvegarder.")
            return

        path = filedialog.asksaveasfilename(
            title="Sauvegarder sous…",
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv")]
        )
        if not path:
            return

        try:
            self.df.to_csv(path, index=False)
        except Exception as e:
            messagebox.showerror("Erreur", f"Impossible de sauvegarder:\n{e}")
            return

        self.csv_path = path
        self.status_var.set(f"Sauvegardé: {path}")

    # ---------- Table / filtres ----------
    def refresh_table(self, df: pd.DataFrame):
        self.cancel_cell_edit()

        for item in self.tree.get_children():
            self.tree.delete(item)

        for idx, row in df.iterrows():
            values = (row["Name"], row["Type"], row["Address"], row["Contacté"], row["Flyer distribué"])
            self.tree.insert("", "end", iid=str(idx), values=values)

        self.status_var.set(f"{len(df)} résultat(s) affiché(s) sur {len(self.df)} total.")

    def apply_filters(self):
        if self.df.empty:
            return

        q = self.search_var.get().strip().lower()
        t = self.type_var.get()

        df = self.df
        if t != "Tous":
            df = df[df["Type"] == t]

        if q:
            mask = (
                df["Name"].astype(str).str.lower().str.contains(q, na=False) |
                df["Address"].astype(str).str.lower().str.contains(q, na=False)
            )
            df = df[mask]

        self.filtered_df = df
        self.refresh_table(df)

    def reset_filters(self):
        if self.df.empty:
            return
        self.search_var.set("")
        self.type_var.set("Tous")
        self.filtered_df = self.df.copy()
        self.refresh_table(self.filtered_df)

    # ---------- Inline edit + toggle ----------
    def on_double_click(self, event):
        if self.df.empty:
            return

        self.cancel_cell_edit()

        region = self.tree.identify("region", event.x, event.y)
        if region != "cell":
            return

        row_id = self.tree.identify_row(event.y)
        col_id = self.tree.identify_column(event.x)
        if not row_id or not col_id:
            return

        col_index = int(col_id.replace("#", "")) - 1
        col_name = self.cols[col_index]
        df_index = int(row_id)

        if col_name in ("Contacté", "Flyer distribué"):
            current = safe_str(self.df.at[df_index, col_name]).strip()
            new_value = "Non" if current == "Oui" else "Oui"
            self.df.at[df_index, col_name] = new_value

            values = list(self.tree.item(row_id, "values"))
            values[col_index] = new_value
            self.tree.item(row_id, values=values)
            return

        self.start_cell_edit(row_id, col_index, col_name)

    def start_cell_edit(self, row_id, col_index, col_name):
        bbox = self.tree.bbox(row_id, f"#{col_index+1}")
        if not bbox:
            return
        x, y, w, h = bbox

        current_values = self.tree.item(row_id, "values")
        current_text = current_values[col_index]

        self._edit_entry = ttk.Entry(self.tree)
        self._edit_entry.insert(0, current_text)
        self._edit_entry.select_range(0, tk.END)
        self._edit_entry.focus()

        self._edit_info = (row_id, col_index, col_name)

        self._edit_entry.place(x=x, y=y, width=w, height=h)
        self._edit_entry.bind("<Return>", self.commit_cell_edit)
        self._edit_entry.bind("<Escape>", lambda e: self.cancel_cell_edit())
        self._edit_entry.bind("<FocusOut>", self.commit_cell_edit)

    def commit_cell_edit(self, event=None):
        if not self._edit_entry or not self._edit_info:
            return

        row_id, col_index, col_name = self._edit_info
        new_text = self._edit_entry.get().strip()

        df_index = int(row_id)
        self.df.at[df_index, col_name] = new_text

        values = list(self.tree.item(row_id, "values"))
        values[col_index] = new_text
        self.tree.item(row_id, values=values)

        self.cancel_cell_edit()

    def cancel_cell_edit(self):
        if self._edit_entry:
            try:
                self._edit_entry.destroy()
            except Exception:
                pass
        self._edit_entry = None
        self._edit_info = None

    # ---------- Seaborn ----------
    def plot_seaborn(self):
        if self.df.empty:
            messagebox.showinfo("Info", "Charge un CSV avant de tracer un graphique.")
            return

        sns.set_theme(style="whitegrid")
        plt.figure(figsize=(7, 4))
        sns.countplot(data=self.df, x="Type")
        plt.title("Nombre de magasins par Type")
        plt.xlabel("Type")
        plt.ylabel("Nombre de magasins")
        plt.tight_layout()
        plt.show()

    # ---------- Geocoding ----------
    def _load_cache(self) -> dict:
        cache = {}
        if os.path.exists(CACHE_FILE):
            try:
                cdf = pd.read_csv(CACHE_FILE)
                for _, r in cdf.iterrows():
                    addr = safe_str(r.get("Address", "")).strip()
                    try:
                        lat = float(r.get("Lat", ""))
                        lon = float(r.get("Lon", ""))
                        if addr:
                            cache[addr] = (lat, lon)
                    except Exception:
                        pass
            except Exception:
                pass
        return cache

    def _append_cache_rows(self, rows):
        if not rows:
            return
        ndf = pd.DataFrame(rows)
        if os.path.exists(CACHE_FILE):
            try:
                old = pd.read_csv(CACHE_FILE)
                out = pd.concat([old, ndf], ignore_index=True)
            except Exception:
                out = ndf
        else:
            out = ndf
        out = out.drop_duplicates(subset=["Address"])
        out.to_csv(CACHE_FILE, index=False)

    def _geocode_one(self, address: str, session: requests.Session):
        params = {"q": address, "limit": 1}
        r = session.get(IGN_GEOCODE_API, params=params, timeout=10)
        r.raise_for_status()
        data = r.json()
        feats = data.get("features", [])
        if not feats:
            return None, None
        lon, lat = feats[0]["geometry"]["coordinates"]
        return float(lat), float(lon)

    def geocode_current(self):
        if self.df.empty:
            messagebox.showinfo("Info", "Charge un CSV avant de géocoder.")
            return

        df_view = self.filtered_df if not self.filtered_df.empty else self.df
        indices = list(df_view.index)
        if not indices:
            messagebox.showinfo("Info", "Aucune ligne à géocoder.")
            return

        cache = self._load_cache()
        new_cache_rows = []

        self.progress_var.set(0)
        self.status_var.set("Géocodage en cours…")
        self.update_idletasks()

        to_geocode = []
        for idx in indices:
            addr = safe_str(self.df.at[idx, "Address"]).strip()
            lat = self.df.at[idx, "Lat"]
            lon = self.df.at[idx, "Lon"]
            if not addr:
                continue
            if lat is not None and lon is not None:
                continue
            to_geocode.append(idx)

        if not to_geocode:
            self.status_var.set("Tout est déjà géocodé (Lat/Lon présents).")
            self.progress_var.set(100)
            return

        max_rps = DEFAULT_MAX_RPS
        delay = 1.0 / max_rps if max_rps > 0 else 0

        with requests.Session() as s:
            total = len(to_geocode)
            for n, idx in enumerate(to_geocode, start=1):
                addr = safe_str(self.df.at[idx, "Address"]).strip()

                if addr in cache:
                    lat, lon = cache[addr]
                else:
                    try:
                        lat, lon = self._geocode_one(addr, s)
                    except Exception:
                        lat, lon = None, None

                    if lat is not None and lon is not None:
                        cache[addr] = (lat, lon)
                        new_cache_rows.append({"Address": addr, "Lat": lat, "Lon": lon})

                self.df.at[idx, "Lat"] = lat
                self.df.at[idx, "Lon"] = lon

                self.progress_var.set((n / total) * 100.0)
                self.status_var.set(f"Géocodage… {n}/{total}")
                self.update_idletasks()

                if delay > 0:
                    time.sleep(delay)

        self._append_cache_rows(new_cache_rows)
        self.apply_filters()

        ok = int(self.df[["Lat", "Lon"]].notna().all(axis=1).sum())
        self.status_var.set(f"Géocodage terminé. Points géocodés: {ok}/{len(self.df)}")
        self.progress_var.set(100)

    # ---------- Map ----------
    def build_map(self, df: pd.DataFrame, html_path="bike_shops_map.html"):
        tmp = df.copy()
        tmp = tmp.dropna(subset=["Lat", "Lon"])
        tmp = tmp[(tmp["Lat"].notna()) & (tmp["Lon"].notna())]

        if tmp.empty:
            raise RuntimeError(
                "Aucun point géocodé. Clique sur “Géocoder (rapide)” ou ajoute Lat/Lon au CSV."
            )

        center = [tmp["Lat"].mean(), tmp["Lon"].mean()]
        m = folium.Map(location=center, zoom_start=12, control_scale=True)

        # --- Groupes pour filtrage (ON/OFF) ---
        fg_todo = folium.FeatureGroup(name="🔴 À contacter", show=True)
        fg_contacted = folium.FeatureGroup(name="🟧 Contacté", show=True)
        fg_flyer = folium.FeatureGroup(name="🟩 Flyer distribué", show=True)

        for _, r in tmp.iterrows():
            contacte = str(r["Contacté"]).strip().lower() == "oui"
            flyer = str(r["Flyer distribué"]).strip().lower() == "oui"

            # --- Couleur + icône + groupe ---
            if flyer:
                color = "green"
                icon = "file-text"
                group = fg_flyer
                status_label = "🟩 Flyer distribué"
            elif contacte:
                color = "orange"
                icon = "phone"
                group = fg_contacted
                status_label = "🟧 Contacté"
            else:
                color = "red"
                icon = "info-sign"
                group = fg_todo
                status_label = "🔴 À contacter"

            popup = (
                f"<b>{r['Name']}</b><br>"
                f"{r['Type']}<br>"
                f"{r['Address']}<br><br>"
                f"<b>Statut:</b> {status_label}<br>"
                f"📞 Contacté : {r['Contacté']}<br>"
                f"📄 Flyer distribué : {r['Flyer distribué']}"
            )

            folium.Marker(
                location=[float(r["Lat"]), float(r["Lon"])],
                popup=folium.Popup(popup, max_width=420),
                tooltip=str(r["Name"]),
                icon=folium.Icon(color=color, icon=icon, prefix="fa"),
            ).add_to(group)

        # Ajoute les groupes à la carte
        fg_todo.add_to(m)
        fg_contacted.add_to(m)
        fg_flyer.add_to(m)

        # --- Contrôle de couches (filtre ON/OFF) ---
        folium.LayerControl(collapsed=False).add_to(m)

        # --- Légende fixe (HTML) ---
        legend_html = """
        <div style="
            position: fixed;
            bottom: 30px;
            left: 30px;
            z-index: 9999;
            background: white;
            padding: 10px 12px;
            border: 2px solid #444;
            border-radius: 8px;
            box-shadow: 0 2px 10px rgba(0,0,0,0.15);
            font-size: 14px;
            ">
        <div style="font-weight: 700; margin-bottom: 8px;">Légende</div>

        <div style="display:flex; align-items:center; gap:8px; margin:4px 0;">
            <span style="width:12px; height:12px; background:#d9534f; display:inline-block; border-radius:50%;"></span>
            <span>🔴 À contacter</span>
        </div>

        <div style="display:flex; align-items:center; gap:8px; margin:4px 0;">
            <span style="width:12px; height:12px; background:#f0ad4e; display:inline-block; border-radius:50%;"></span>
            <span>🟧 Contacté (📞)</span>
        </div>

        <div style="display:flex; align-items:center; gap:8px; margin:4px 0;">
            <span style="width:12px; height:12px; background:#5cb85c; display:inline-block; border-radius:50%;"></span>
            <span>🟩 Flyer distribué (📄)</span>
        </div>

        <div style="margin-top:8px; color:#666; font-size:12px;">
            Utilise le menu en haut à droite pour filtrer.
        </div>
        </div>
        """
        m.get_root().html.add_child(folium.Element(legend_html))

        m.save(html_path)
        return html_path
    
    def open_map(self):
        if self.df.empty:
            messagebox.showinfo("Info", "Charge un CSV avant de générer une carte.")
            return

        df_view = self.filtered_df if not self.filtered_df.empty else self.df

        try:
            html = self.build_map(df_view)
        except Exception as e:
            messagebox.showerror("Erreur carte", str(e))
            return

        webbrowser.open("file://" + os.path.abspath(html))
        self.status_var.set(f"Carte générée: {os.path.abspath(html)}")




if __name__ == "__main__":
    app = BikeShopApp()
    app.mainloop()
