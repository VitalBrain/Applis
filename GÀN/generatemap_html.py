"""
build_leaflet_site_from_csv_FULL_BACKBUTTON.py

✅ Generates a self-hosted Leaflet site (ready for Netlify) from a CSV:
- Franchise vs Independent styling (Oui/Non) + fixed legend
- Layer filter ON/OFF
- Shop search (Name + Address) via Leaflet.Search
- City search worldwide (Nominatim) via Leaflet Control Geocoder
- Auto-center on user location (browser geolocation)
- Google Maps link in each popup
- 🔙 "Retour" button that goes to the previous page (window.history.back)

Output:
  site/
    index.html
    assets/   (all JS/CSS downloaded locally)

CSV required columns:
  Name, Franchise, Lat, Lon
Optional:
  Address

Install:
  pip install pandas requests

Run:
  python build_leaflet_site_from_csv_FULL_BACKBUTTON.py

Deploy to Netlify:
  Zip the whole "site/" folder (must include "assets/") and upload the ZIP.
"""

import os
import sys
import json
import time
import shutil
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import pandas as pd
import requests


# -----------------------------
# Assets to self-host
# -----------------------------
# Leaflet + MarkerCluster from cdnjs (stable)
# Leaflet.Search from unpkg
# Leaflet-Control-Geocoder from unpkg
ASSETS = [
    # Leaflet
    ("leaflet.css", "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.css"),
    ("leaflet.js",  "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.js"),

    # MarkerCluster
    ("MarkerCluster.css", "https://cdnjs.cloudflare.com/ajax/libs/leaflet.markercluster/1.5.3/MarkerCluster.css"),
    ("MarkerCluster.Default.css", "https://cdnjs.cloudflare.com/ajax/libs/leaflet.markercluster/1.5.3/MarkerCluster.Default.css"),
    ("leaflet.markercluster.js", "https://cdnjs.cloudflare.com/ajax/libs/leaflet.markercluster/1.5.3/leaflet.markercluster.js"),

    # Leaflet.Search (shop search)
    ("leaflet-search.min.css", "https://unpkg.com/leaflet-search@3.0.2/dist/leaflet-search.min.css"),
    ("leaflet-search.min.js",  "https://unpkg.com/leaflet-search@3.0.2/dist/leaflet-search.min.js"),

    # Leaflet Control Geocoder (city search)
    ("Control.Geocoder.css", "https://unpkg.com/leaflet-control-geocoder@2.2.0/dist/Control.Geocoder.css"),
    ("Control.Geocoder.js",  "https://unpkg.com/leaflet-control-geocoder@2.2.0/dist/Control.Geocoder.js"),
]


def norm_franchise(v: str) -> str:
    s = str(v).strip().lower()
    if s in ("oui", "yes", "true", "1", "y"):
        return "Oui"
    if s in ("non", "no", "false", "0", "n", ""):
        return "Non"
    return "Inconnu"


def download(url: str, out_path: str, retries: int = 3):
    headers = {"User-Agent": "leaflet-site-builder/1.0 (self-host assets)"}
    last_err = None
    for _ in range(retries):
        try:
            r = requests.get(url, headers=headers, timeout=60)
            r.raise_for_status()
            with open(out_path, "wb") as f:
                f.write(r.content)
            return
        except Exception as e:
            last_err = e
            time.sleep(1.2)
    raise last_err  # type: ignore


def ensure_assets(assets_dir: str, status_cb=None):
    os.makedirs(assets_dir, exist_ok=True)
    for fname, url in ASSETS:
        out = os.path.join(assets_dir, fname)
        if os.path.exists(out) and os.path.getsize(out) > 0:
            continue
        if status_cb:
            status_cb(f"Downloading asset: {fname}")
        download(url, out_path=out)


def build_site(csv_path: str, out_dir: str, status_cb=None):
    if status_cb:
        status_cb("Reading CSV…")

    df = pd.read_csv(csv_path)

    required = {"Name", "Franchise", "Lat", "Lon"}
    if not required.issubset(df.columns):
        raise ValueError(
            f"CSV must contain at least: {sorted(required)}\n"
            f"Found columns: {list(df.columns)}\n\n"
            f"Optional: Address"
        )

    if "Address" not in df.columns:
        df["Address"] = ""

    df["Name"] = df["Name"].fillna("").astype(str)
    df["Address"] = df["Address"].fillna("").astype(str)
    df["FranchiseNorm"] = df["Franchise"].apply(norm_franchise)

    df = df.dropna(subset=["Lat", "Lon"]).copy()
    if df.empty:
        raise RuntimeError("No valid points: Lat/Lon are missing on all rows.")

    df["Lat"] = df["Lat"].astype(float)
    df["Lon"] = df["Lon"].astype(float)

    points = []
    for _, r in df.iterrows():
        name = r["Name"].strip() if r["Name"].strip() else "Bike Shop"
        addr = r["Address"].strip()
        fran = r["FranchiseNorm"]
        points.append({
            "name": name,
            "address": addr,
            "franchise": fran,
            "lat": float(r["Lat"]),
            "lon": float(r["Lon"]),
            "q": (name + " " + addr).strip(),  # search index
        })

    # Recreate output dir
    if os.path.exists(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    assets_dir = os.path.join(out_dir, "assets")

    # Download assets
    ensure_assets(assets_dir, status_cb=status_cb)

    if status_cb:
        status_cb("Generating index.html…")

    center_lat = sum(p["lat"] for p in points) / len(points)
    center_lon = sum(p["lon"] for p in points) / len(points)

    data_js = json.dumps(points, ensure_ascii=False)

    html = f"""<!doctype html>
<html lang="fr">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Bike Shops Map</title>

  <link rel="stylesheet" href="assets/leaflet.css" />
  <link rel="stylesheet" href="assets/MarkerCluster.css" />
  <link rel="stylesheet" href="assets/MarkerCluster.Default.css" />
  <link rel="stylesheet" href="assets/leaflet-search.min.css" />
  <link rel="stylesheet" href="assets/Control.Geocoder.css" />

  <style>
    html, body {{
      height: 100%;
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, Arial, sans-serif;
    }}
    #map {{
      height: 100vh;
      width: 100%;
    }}

    /* Fixed legend */
    .legend {{
      position: fixed;
      bottom: 24px;
      left: 24px;
      z-index: 9999;
      background: white;
      padding: 10px 12px;
      border: 2px solid #444;
      border-radius: 10px;
      box-shadow: 0 2px 12px rgba(0,0,0,0.15);
      font-size: 14px;
      line-height: 1.25;
    }}
    .legend-title {{
      font-weight: 700;
      margin-bottom: 8px;
    }}
    .legend-row {{
      display: flex;
      align-items: center;
      gap: 8px;
      margin: 6px 0;
    }}
    .dot {{
      width: 12px;
      height: 12px;
      border-radius: 50%;
      display: inline-block;
    }}
    .muted {{
      margin-top: 8px;
      color: #666;
      font-size: 12px;
    }}

    /* Slight polish for controls */
    .leaflet-control-search {{
      border-radius: 10px !important;
      box-shadow: 0 2px 10px rgba(0,0,0,0.2) !important;
    }}
    .leaflet-control-geocoder {{
      border-radius: 10px !important;
      box-shadow: 0 2px 10px rgba(0,0,0,0.2) !important;
    }}

    /* Debug banner if Leaflet doesn't load */
    #fatal {{
      position: fixed;
      top: 14px;
      left: 14px;
      z-index: 10000;
      background: #fff3cd;
      border: 1px solid #ffeeba;
      padding: 10px 12px;
      border-radius: 10px;
      display: none;
    }}
  </style>
</head>
<body>
  <div id="map"></div>

  <div class="legend">
    <div class="legend-title">Légende</div>
    <div class="legend-row">
      <span class="dot" style="background:#7b2cbf;"></span>
      <span>🟣 Franchise (Oui)</span>
    </div>
    <div class="legend-row">
      <span class="dot" style="background:#1f77b4;"></span>
      <span>🔵 Indépendant (Non)</span>
    </div>
    <div class="muted">
      • Filtres : menu en haut à droite<br>
      • Recherche magasins : loupe en haut à gauche<br>
      • Recherche ville : geocoder (Nominatim)<br>
      • Bouton ← Return : page précédente
    </div>
  </div>

  <div id="fatal">
    <b>Erreur :</b> Leaflet ne s’est pas chargé.<br>
    Vérifie que <code>assets/leaflet.js</code> et <code>assets/leaflet.css</code> sont bien déployés.
  </div>

  <script src="assets/leaflet.js"></script>
  <script src="assets/leaflet.markercluster.js"></script>
  <script src="assets/leaflet-search.min.js"></script>
  <script src="assets/Control.Geocoder.js"></script>

  <script>
    if (!window.L) {{
      document.getElementById('fatal').style.display = 'block';
      throw new Error("Leaflet not loaded");
    }}

    const DATA = {data_js};

    const map = L.map('map', {{ zoomControl: true }}).setView([{center_lat}, {center_lon}], 5);

    // Base tiles (OSM)
    L.tileLayer('https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png', {{
      maxZoom: 19,
      attribution: '&copy; OpenStreetMap contributors'
    }}).addTo(map);

    // 🔙 Back to previous page button (browser history)
    const BackPageControl = L.Control.extend({{
      options: {{ position: 'topright' }},
      onAdd: function () {{
        const container = L.DomUtil.create('div', 'leaflet-bar leaflet-control');
        container.title = "Return";
        container.style.background = "#fff";
        container.style.cursor = "pointer";
        container.style.padding = "6px 10px";
        container.style.fontSize = "14px";
        container.style.fontWeight = "600";
        container.style.borderRadius = "4px";
        container.style.userSelect = "none";
        container.innerHTML = "← Retour";

        L.DomEvent.on(container, 'click', function (e) {{
          L.DomEvent.stop(e);
          window.history.back();
        }});

        return container;
      }}
    }});
    map.addControl(new BackPageControl());

    // ✅ Auto-center on user's location (if allowed)
    if (navigator.geolocation) {{
      navigator.geolocation.getCurrentPosition(
        (pos) => {{
          const userLat = pos.coords.latitude;
          const userLon = pos.coords.longitude;

          map.setView([userLat, userLon], 13);

          L.circleMarker([userLat, userLon], {{
            radius: 8,
            color: "#111",
            fillColor: "#2ecc71",
            fillOpacity: 0.9
          }}).addTo(map).bindPopup("Vous êtes ici");
        }},
        (err) => {{
          console.log("Geolocation unavailable:", err);
        }},
        {{ enableHighAccuracy: true, timeout: 8000, maximumAge: 60000 }}
      );
    }}

    // ✅ City/address search worldwide (Nominatim) via Leaflet Control Geocoder
    L.Control.geocoder({{
      defaultMarkGeocode: true
    }})
    .on('markgeocode', function(e) {{
      map.setView(e.geocode.center, 13);
    }})
    .addTo(map);

    // Marker clusters per group (for filter)
    const fgFranchise = L.markerClusterGroup();
    const fgIndep = L.markerClusterGroup();
    const fgUnknown = L.markerClusterGroup();

    // Layer group used for shop search
    const searchLayer = L.layerGroup();

    function markerStyle(fran) {{
      if (fran === "Oui") {{
        return {{ color:"#7b2cbf", fillColor:"#7b2cbf", fillOpacity:0.85, radius:7 }};
      }}
      if (fran === "Non") {{
        return {{ color:"#1f77b4", fillColor:"#1f77b4", fillOpacity:0.85, radius:7 }};
      }}
      return {{ color:"#888", fillColor:"#888", fillOpacity:0.85, radius:7 }};
    }}

    // Add points
    DATA.forEach(p => {{
      const gmapsUrl = `https://www.google.com/maps/search/?api=1&query=${{p.lat}},${{p.lon}}`;

      const popup = `
        <div style="min-width:260px">
          <div style="font-weight:700; font-size:14px">${{p.name}}</div>
          <div style="margin:6px 0">
            <div><b>Franchise:</b> ${{p.franchise}}</div>
            <div><b>Adresse:</b> ${{p.address ? p.address : "(non renseignée)"}}</div>
          </div>
          <div style="margin-top:10px">
            <a href="${{gmapsUrl}}" target="_blank"
               style="display:inline-block;padding:6px 10px;background:#111;color:#fff;border-radius:8px;text-decoration:none;font-size:13px;">
              📍 Ouvrir dans Google Maps
            </a>
          </div>
        </div>
      `;

      const cm = L.circleMarker([p.lat, p.lon], markerStyle(p.franchise))
        .bindPopup(popup);

      // Leaflet.Search uses marker.options.title
      cm.options.title = p.q; // Name + Address

      if (p.franchise === "Oui") {{
        fgFranchise.addLayer(cm);
      }} else if (p.franchise === "Non") {{
        fgIndep.addLayer(cm);
      }} else {{
        fgUnknown.addLayer(cm);
      }}

      searchLayer.addLayer(cm);
    }});

    // Add groups to map (unknown hidden by default)
    fgFranchise.addTo(map);
    fgIndep.addTo(map);

    // Layers control (filter)
    L.control.layers(null, {{
      "🟣 Franchise (Oui)": fgFranchise,
      "🔵 Indépendant (Non)": fgIndep,
      "⚪ Inconnu": fgUnknown
    }}, {{ collapsed: false }}).addTo(map);

    // ✅ Shop search (Name + Address)
    const searchControl = new L.Control.Search({{
      layer: searchLayer,
      propertyName: 'title',
      marker: false,
      moveToLocation: function(latlng, title, map) {{
        map.setView(latlng, 14);
      }},
      textPlaceholder: 'Rechercher un magasin (nom/adresse)…',
      position: 'topleft'
    }});
    map.addControl(searchControl);

  </script>
</body>
</html>
"""

    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)

    if status_cb:
        status_cb("✅ Done. Zip and upload the whole site/ folder to Netlify.")


# -----------------------------
# GUI
# -----------------------------
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("CSV → Netlify Leaflet Site (FULL + Back Button)")
        self.geometry("980x280")
        self.resizable(False, False)

        self.csv_path = tk.StringVar(value="")
        self.out_dir = tk.StringVar(value=os.path.abspath("site"))
        self.status = tk.StringVar(value="Choose a CSV, then generate site/.")

        self._build_ui()

    def _build_ui(self):
        frm = ttk.Frame(self, padding=14)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="CSV file:").grid(row=0, column=0, sticky="w")
        ttk.Entry(frm, textvariable=self.csv_path, width=102).grid(row=1, column=0, columnspan=2, sticky="we", pady=(4, 8))
        ttk.Button(frm, text="Choose CSV…", command=self.choose_csv).grid(row=1, column=2, padx=(8, 0))

        ttk.Label(frm, text="Output folder (deploy this folder to Netlify):").grid(row=2, column=0, sticky="w")
        ttk.Entry(frm, textvariable=self.out_dir, width=70).grid(row=3, column=0, sticky="w", pady=(4, 0))
        ttk.Button(frm, text="Choose…", command=self.choose_out_dir).grid(row=3, column=1, sticky="w", padx=(8, 0))

        btns = ttk.Frame(frm)
        btns.grid(row=4, column=0, columnspan=3, sticky="w", pady=(18, 0))
        ttk.Button(btns, text="Generate site/", command=self.generate).pack(side="left")
        ttk.Button(btns, text="Open index.html", command=self.open_index).pack(side="left", padx=8)
        ttk.Button(btns, text="Open folder", command=self.open_folder).pack(side="left")

        ttk.Label(frm, textvariable=self.status).grid(row=5, column=0, columnspan=3, sticky="w", pady=(14, 0))

    def choose_csv(self):
        path = filedialog.askopenfilename(title="Select a CSV", filetypes=[("CSV", "*.csv"), ("All", "*.*")])
        if path:
            self.csv_path.set(path)
            self.status.set("CSV selected. Click Generate site/.")

    def choose_out_dir(self):
        path = filedialog.askdirectory(title="Select output folder")
        if path:
            self.out_dir.set(path)

    def generate(self):
        csv_path = self.csv_path.get().strip()
        out_dir = self.out_dir.get().strip()

        if not csv_path or not os.path.exists(csv_path):
            messagebox.showerror("Error", "Please choose a valid CSV file.")
            return
        if not out_dir:
            messagebox.showerror("Error", "Please choose an output folder.")
            return

        def status_cb(msg):
            self.status.set(msg)
            self.update_idletasks()

        try:
            build_site(csv_path, out_dir, status_cb=status_cb)
        except Exception as e:
            messagebox.showerror("Generation error", str(e))
            self.status.set("Error.")
            return

        self.status.set(f"✅ Site ready: {out_dir} (zip this folder and upload to Netlify)")

    def open_index(self):
        idx = os.path.join(self.out_dir.get().strip(), "index.html")
        if os.path.exists(idx):
            import webbrowser
            webbrowser.open("file://" + os.path.abspath(idx))
        else:
            messagebox.showinfo("Info", "index.html not found. Generate the site first.")

    def open_folder(self):
        folder = self.out_dir.get().strip() or os.getcwd()
        try:
            if os.name == "nt":
                os.startfile(folder)  # type: ignore
            elif sys.platform == "darwin":
                os.system(f'open "{folder}"')
            else:
                os.system(f'xdg-open "{folder}"')
        except Exception:
            pass


if __name__ == "__main__":
    app = App()
    app.mainloop()
