import osmnx as ox
import networkx as nx
import random
import requests
import time
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# --- AJOUT DE CETTE LIGNE DE SÉCURITÉ ---
ox.settings.overpass_endpoint = "https://z.overpass-api.de/api/interpreter"

app = FastAPI(title="Starva App")

# --- AJOUT DU BOUCLIER ANTI-BLOCAGE (CORS) ---
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Autorise n'importe quel téléphone à s'y connecter
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# ---------------------------------------------

rayon_actuel = 3000
POINT_DEPART = (44.823, -0.445)

print(f"Démarrage du serveur et pré-chargement de la carte (Rayon: {rayon_actuel}m)...")
G_BASE = ox.graph_from_point(POINT_DEPART, dist=rayon_actuel, network_type='walk')
NOEUD_DEPART = ox.nearest_nodes(G_BASE, POINT_DEPART[1], POINT_DEPART[0])
print("Serveur prêt ! (Double système altimétrique activé)")

def calculer_denivele_api(boucle, graphe):
    pas = max(1, len(boucle) // 30)
    noeuds_echantillon = boucle[::pas]
    
    lats = [f"{graphe.nodes[n]['y']:.5f}" for n in noeuds_echantillon]
    lons = [f"{graphe.nodes[n]['x']:.5f}" for n in noeuds_echantillon]
    
    url_meteo = f"https://api.open-meteo.com/v1/elevation?latitude={','.join(lats)}&longitude={','.join(lons)}"
    try:
        rep = requests.get(url_meteo, timeout=5)
        if rep.status_code == 200:
            data = rep.json()
            if 'elevation' in data:
                elevs = data['elevation']
                d_plus = sum(max(0, elevs[i] - elevs[i-1]) for i in range(1, len(elevs)) if elevs[i] is not None and elevs[i-1] is not None)
                print(f"✅ D+ calculé (Open-Meteo) : {d_plus:.1f}m")
                return d_plus
    except:
        pass

    print("⚠️ Open-Meteo bloqué. Bascule sur l'API de secours OpenTopoData...")
    locations = "|".join([f"{lat},{lon}" for lat, lon in zip(lats, lons)])
    url_topo = f"https://api.opentopodata.org/v1/mapzen?locations={locations}"
    try:
        rep = requests.get(url_topo, timeout=5)
        if rep.status_code == 200:
            data = rep.json()
            if 'results' in data:
                elevs = [res['elevation'] for res in data['results'] if res['elevation'] is not None]
                d_plus = sum(max(0, elevs[i] - elevs[i-1]) for i in range(1, len(elevs)))
                print(f"✅ D+ calculé (OpenTopoData) : {d_plus:.1f}m")
                return d_plus
    except:
        pass
        
    print("❌ Toutes les API sont bloquées.")
    return 0

@app.get("/api/generer")
def api_generer(distance: int = 5000, denivele: int = 80, preference: str = "hybride"):
    global G_BASE, NOEUD_DEPART, rayon_actuel
    debut = time.time()
    
    rayon_necessaire = (distance / 2) + 500
    if rayon_necessaire > rayon_actuel:
        try:
            print(f"Téléchargement d'une zone étendue ({rayon_necessaire}m)...")
            G_NOUVEAU = ox.graph_from_point(POINT_DEPART, dist=rayon_necessaire, network_type='walk')
            G_BASE = G_NOUVEAU
            NOEUD_DEPART = ox.nearest_nodes(G_BASE, POINT_DEPART[1], POINT_DEPART[0])
            rayon_actuel = rayon_necessaire
        except: pass 
            
    G = G_BASE.copy() 
    for u, v, k, data in G.edges(keys=True, data=True):
        highway = str(data.get('highway', ''))
        surface = str(data.get('surface', ''))
        poids = data.get('length', 10)
        
        if preference == "trail":
            if 'asphalt' in surface or 'primary' in highway or 'secondary' in highway or 'residential' in highway: poids *= 5
            elif 'dirt' in surface or 'path' in highway or 'track' in highway: poids *= 0.8
        elif preference == "route":
            if 'dirt' in surface or 'path' in highway or 'track' in highway: poids *= 5
                
        data['poids_calcule'] = poids * random.uniform(0.6, 1.4)

    distance_mi = distance / 2
    distances_physiques = nx.single_source_dijkstra_path_length(G, NOEUD_DEPART, weight='length')
    noeuds_candidats = [n for n, dist_phys in distances_physiques.items() if (distance_mi * 0.7) <= dist_phys <= (distance_mi * 1.3)]
    
    if not noeuds_candidats: return {"status": "error"}

    random.shuffle(noeuds_candidats)
    boucles_candidats = []
    
    for n in noeuds_candidats[:40]:
        if time.time() - debut > 25: break
        try:
            chem_aller = nx.shortest_path(G, NOEUD_DEPART, n, weight='poids_calcule')
            dist_aller = sum(G[u][v][0]['length'] for u, v in zip(chem_aller[:-1], chem_aller[1:]))
            
            for u, v in zip(chem_aller[:-1], chem_aller[1:]):
                if G.has_edge(u, v): G[u][v][0]['poids_calcule'] *= 100
                if G.has_edge(v, u): G[v][u][0]['poids_calcule'] *= 100
                
            chem_retour = nx.shortest_path(G, n, NOEUD_DEPART, weight='poids_calcule')
            dist_totale = dist_aller + sum(G[u][v][0]['length'] for u, v in zip(chem_retour[:-1], chem_retour[1:]))
            
            for u, v in zip(chem_aller[:-1], chem_aller[1:]):
                if G.has_edge(u, v): G[u][v][0]['poids_calcule'] /= 100
                if G.has_edge(v, u): G[v][u][0]['poids_calcule'] /= 100
            
            if (distance * 0.8) <= dist_totale <= (distance * 1.2):
                boucles_candidats.append((chem_aller + chem_retour[1:], dist_totale))
        except: pass

    if not boucles_candidats: return {"status": "error"}

    boucles_candidats.sort(key=lambda x: abs(x[1] - distance))
    
    meilleur_chemin = None
    meilleur_score = float('inf')
    
    print(f"Évaluation altimétrique de {min(3, len(boucles_candidats))} tracés...")
    for boucle_complete, dist_totale in boucles_candidats[:3]:
        d_plus = calculer_denivele_api(boucle_complete, G)
        
        score_dist = abs(dist_totale - distance)
        score_den = abs(d_plus - denivele) * 3 
        score_total = score_dist + score_den
        
        if score_total < meilleur_score:
            meilleur_score = score_total
            coords = []
            for u, v in zip(boucle_complete[:-1], boucle_complete[1:]):
                edge_data = G.get_edge_data(u, v)[0]
                if 'geometry' in edge_data: coords.extend([(y, x) for x, y in edge_data['geometry'].coords])
                else: coords.extend([(G.nodes[u]['y'], G.nodes[u]['x']), (G.nodes[v]['y'], G.nodes[v]['x'])])
            
            meilleur_chemin = {"status": "success", "coords": coords, "distance": dist_totale, "denivele": d_plus}
            
        time.sleep(1)

    if meilleur_chemin: return meilleur_chemin
    return {"status": "error"}

@app.get("/", response_class=HTMLResponse)
def app_mobile():
    return """
    <!DOCTYPE html>
    <html lang="fr">
    <head>
        <title>Starva</title>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
        <link href="https://fonts.googleapis.com/css2?family=Poppins:wght@300;400;600;800&display=swap" rel="stylesheet">
        <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css">
        <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
        <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
        <style>
            :root { --primary: #fc4c02; --bg: #121212; --bg-card: #1e1e1e; --text: #ffffff; --text-muted: #aaaaaa; }
            body, html { margin: 0; padding: 0; font-family: 'Poppins', sans-serif; background: var(--bg); color: var(--text); height: 100%; overflow: hidden; }
            
            .navbar { background: var(--bg-card); display: flex; justify-content: space-around; padding: 15px; position: fixed; bottom: 0; width: 100%; border-top: 1px solid #333; z-index: 1000; }
            .nav-item { color: var(--text-muted); text-align: center; font-size: 1.2rem; cursor: pointer; transition: 0.3s; }
            .nav-item.active { color: var(--primary); }
            
            .view { display: none; height: calc(100vh - 60px); overflow-y: auto; padding: 20px; box-sizing: border-box; }
            .view.active { display: block; }
            
            @keyframes gradientBG { 0% { background-position: 0% 50%; } 50% { background-position: 100% 50%; } 100% { background-position: 0% 50%; } }
            #view-generator { background: linear-gradient(-45deg, #0f2027, #203a43, #2c5364, #000000); background-size: 400% 400%; animation: gradientBG 15s ease infinite; padding: 0; }
            #view-generator.active { display: flex; align-items: center; justify-content: center; }
            
            .form-container { background: rgba(20, 20, 20, 0.6); backdrop-filter: blur(15px); -webkit-backdrop-filter: blur(15px); padding: 35px 25px; border-radius: 20px; box-shadow: 0 15px 35px rgba(0,0,0,0.5); border: 1px solid rgba(255, 255, 255, 0.05); width: 90%; max-width: 420px; }
            .form-container h1 { font-weight: 800; font-size: 2.2rem; margin: 0 0 5px 0; text-align: center; background: -webkit-linear-gradient(45deg, #fc4c02, #ffb75e); -webkit-background-clip: text; -webkit-text-fill-color: transparent; }
            p.subtitle { color: var(--text-muted); text-align: center; margin-bottom: 30px; font-weight: 300; font-size: 0.95rem; }
            
            .input-group { position: relative; margin-bottom: 25px; }
            .input-group i { position: absolute; top: 40px; left: 15px; color: var(--text-muted); font-size: 1.1rem; pointer-events: none; }
            label { font-weight: 600; font-size: 0.9rem; margin-bottom: 8px; display: block; color: #ddd; letter-spacing: 0.5px; }
            input, select { width: 100%; padding: 14px 14px 14px 45px; background: rgba(0, 0, 0, 0.4); border: 1px solid rgba(255, 255, 255, 0.1); border-radius: 12px; color: white; font-size: 1rem; font-family: 'Poppins', sans-serif; box-sizing: border-box; transition: all 0.3s ease; }
            input:focus, select:focus { outline: none; border-color: var(--primary); box-shadow: 0 0 15px rgba(252, 76, 2, 0.3); background: rgba(0, 0, 0, 0.6); }
            select { appearance: none; cursor: pointer; }
            
            button { width: 100%; padding: 16px; margin-top: 5px; background: linear-gradient(45deg, var(--primary), #ff7b00); color: white; border: none; border-radius: 12px; font-size: 1.1rem; font-weight: 800; text-transform: uppercase; letter-spacing: 1.5px; cursor: pointer; box-shadow: 0 5px 15px rgba(252, 76, 2, 0.3); }
            
            .loading-zone { display: none; text-align: center; margin-top: 20px; min-height: 60px; }
            .loading-text { color: var(--primary); font-weight: 600; font-size: 1rem; animation: pulse 1.5s infinite; padding: 0 10px; }
            @keyframes pulse { 0% { opacity: 0.6; } 50% { opacity: 1; text-shadow: 0 0 10px rgba(252,76,2,0.5); } 100% { opacity: 0.6; } }

            #map { width: 100%; height: 50vh; border-radius: 12px; margin-bottom: 20px; background: #000; z-index: 1;}
            .leaflet-tile-pane { filter: invert(100%) hue-rotate(180deg) brightness(95%) contrast(90%); }
            
            .route-info-overlay { position: absolute; top: 15px; left: 50%; transform: translateX(-50%); background: rgba(20, 20, 20, 0.85); backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px); border: 1px solid var(--primary); padding: 8px 18px; border-radius: 20px; z-index: 1000; display: none; color: #ddd; font-size: 0.9rem; box-shadow: 0 5px 15px rgba(0,0,0,0.6); white-space: nowrap; pointer-events: none; }
            .route-info-overlay span { color: var(--primary); font-weight: 800; font-size: 1.05rem; }
            
            .view h1 { font-weight: 800; color: var(--primary); margin-top: 0; }
            .dashboard { display: flex; justify-content: space-between; text-align: center; background: var(--bg-card); padding: 15px; border-radius: 12px; margin-bottom: 20px; }
            .dash-value { font-size: 1.5rem; font-weight: 800; }
            .dash-label { font-size: 0.7rem; color: var(--text-muted); text-transform: uppercase; }
            
            .history-card { background: var(--bg-card); padding: 15px; border-radius: 12px; margin-bottom: 10px; border-left: 5px solid var(--primary); }
            .history-title { font-weight: 600; font-size: 1.1rem; }
            .history-stats { display: flex; justify-content: space-between; margin-top: 10px; color: var(--text-muted); font-size: 0.9rem; }
        </style>
    </head>
    <body>
        
        <div id="view-generator" class="view active">
            <div class="form-container">
                <h1>Starva</h1>
                <p class="subtitle">Générateur de boucle d'entraînement</p>
                
                <div class="input-group">
                    <label>Distance cible (m)</label>
                    <i class="fa-solid fa-route"></i>
                    <input type="number" id="gen-distance" value="5000">
                </div>
                
                <div class="input-group">
                    <label>Dénivelé positif (D+ en m)</label>
                    <i class="fa-solid fa-mountain"></i>
                    <input type="number" id="gen-denivele" value="80">
                </div>
                
                <div class="input-group">
                    <label>Terrain</label>
                    <i class="fa-solid fa-leaf"></i>
                    <select id="gen-preference">
                        <option value="route">Route</option>
                        <option value="trail">Trail</option>
                        <option value="hybride" selected>Hybride</option>
                    </select>
                </div>
                
                <button onclick="genererBoucle()" id="btn-gen">Tracer mon parcours</button>
                
                <div class="loading-zone" id="loading-zone">
                    <i class="fa-solid fa-circle-notch fa-spin" style="color: #fc4c02; font-size: 2rem; margin-bottom: 10px;"></i>
                    <div class="loading-text" id="loading-text">Analyse topographique en cours...</div>
                </div>
            </div>
        </div>

        <div id="view-run" class="view" style="padding-top:20px;">
            <h1>Activité</h1>
            
            <div style="position: relative;">
                <div id="map"></div>
                <div id="route-info" class="route-info-overlay">
                    📍 <span id="info-dist">0.00</span> km &nbsp;|&nbsp; ⛰️ <span id="info-den">0</span>m D+
                </div>
            </div>
            
            <div class="dashboard">
                <div><div class="dash-value" id="run-time">00:00:00</div><div class="dash-label">Temps</div></div>
                <div><div class="dash-value" id="run-dist">0.00</div><div class="dash-label">Distance (km)</div></div>
                <div><div class="dash-value" id="run-pace">--:--</div><div class="dash-label">Allure (min/km)</div></div>
            </div>
            
            <button id="btn-start" onclick="toggleRun()">Commencer la course</button>
            <button id="btn-save" onclick="saveRun()" style="display:none; background:#2e7d32; margin-top:10px;">Terminer & Sauvegarder</button>
        </div>

        <div id="view-history" class="view" style="padding-top:20px;">
            <h1>Profil</h1>
            <p style="color:var(--text-muted); margin-bottom:20px; font-size:0.9rem;">Tes exploits enregistrés</p>
            <div id="history-container"></div>
        </div>

        <div class="navbar">
            <div class="nav-item active" onclick="switchView('generator', this)"><i class="fa-solid fa-route"></i></div>
            <div class="nav-item" onclick="switchView('run', this)"><i class="fa-solid fa-play"></i></div>
            <div class="nav-item" onclick="switchView('history', this)"><i class="fa-solid fa-user"></i></div>
        </div>

        <script>
            function switchView(viewName, element) {
                document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
                document.querySelectorAll('.nav-item').forEach(i => i.classList.remove('active'));
                document.getElementById('view-' + viewName).classList.add('active');
                element.classList.add('active');
                
                if(viewName === 'run') { initMap(); if(map) map.invalidateSize(); }
                if(viewName === 'history') loadHistory();
            }

            let map, polyline, userMarker, startMarker;
            let watchId = null;
            let isRunning = false;
            let runStartTime;
            let runTimer;
            let elapsedTime = 0; // LA MÉMOIRE DU CHRONO
            let totalDistance = 0; 
            let lastPos = null;
            let textInterval = null;

            function initMap() {
                if (map) return; 
                map = L.map('map', {zoomControl: false}).setView([44.823, -0.445], 15);
                L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { attribution: '&copy; OpenStreetMap' }).addTo(map);
            }

            async function genererBoucle() {
                document.getElementById('btn-gen').style.display = 'none';
                document.getElementById('loading-zone').style.display = 'block';
                
                const phrases = [
                    "Analyse topographique en cours...",
                    "Optimisation du tracé pour exploser la barre des 50 minutes...",
                    "Simulation d'une course-poursuite dans Dead by Daylight...",
                    "Calcul du chemin le plus douloureux possible...",
                    "Vérification de la solidité de tes genoux...",
                    "L'algorithme crache ses poumons, reste en ligne...",
                    "Recherche d'un parcours avec 100% de faux-plats bien vicieux...",
                    "Optimisation du parcours pour éviter de croiser ton ex...",
                    "Négociation avec tes mollets pour qu'ils acceptent la sortie...",
                ];
                
                let i = 0;
                const textEl = document.getElementById('loading-text');
                textEl.innerText = phrases[0];
                textInterval = setInterval(() => {
                    i = (i + 1) % phrases.length;
                    textEl.innerText = phrases[i];
                }, 3000);
                
                let dist = document.getElementById('gen-distance').value;
                let den = document.getElementById('gen-denivele').value;
                let pref = document.getElementById('gen-preference').value;
                
                const controller = new AbortController();
                const timeoutId = setTimeout(() => controller.abort(), 130000);
                
                try {
                    const response = await fetch(`/api/generer?distance=${dist}&denivele=${den}&preference=${pref}`, {
                        signal: controller.signal
                    });
                    const data = await response.json();
                    
                    clearTimeout(timeoutId);
                    clearInterval(textInterval);
                    document.getElementById('loading-zone').style.display = 'none';
                    document.getElementById('btn-gen').style.display = 'block';
                    
                    if(data.status === "success") {
                        document.getElementById('info-dist').innerText = (data.distance / 1000).toFixed(2);
                        document.getElementById('info-den').innerText = Math.round(data.denivele);
                        document.getElementById('route-info').style.display = 'block';

                        document.querySelectorAll('.nav-item')[1].click();
                        
                        if(polyline) map.removeLayer(polyline);
                        polyline = L.polyline(data.coords, {color: '#fc4c02', weight: 5}).addTo(map);
                        
                        if(startMarker) map.removeLayer(startMarker);
                        startMarker = L.circleMarker(data.coords[0], {color: '#ffffff', fillColor: '#2e7d32', fillOpacity: 1, radius: 6}).addTo(map);
                        
                        map.fitBounds(polyline.getBounds(), {padding: [30, 30]});
                    }
                } catch(e) {
                    clearInterval(textInterval);
                    document.getElementById('loading-zone').style.display = 'none';
                    document.getElementById('btn-gen').style.display = 'block';
                }
            }

            function toggleRun() {
                const btn = document.getElementById('btn-start');
                
                if(!isRunning) {
                    // DÉMARRER OU REPRENDRE
                    isRunning = true;
                    btn.innerText = "Pause";
                    btn.style.background = "#c62828";
                    document.getElementById('btn-save').style.display = "block";
                    
                    // On soustrait le temps déjà écoulé pour que le chrono reprenne où il s'est arrêté !
                    runStartTime = Date.now() - elapsedTime; 
                    runTimer = setInterval(updateDashboard, 1000);
                    
                    if (navigator.geolocation) {
                        watchId = navigator.geolocation.watchPosition(
                            updatePosition, 
                            (e) => {}, 
                            {enableHighAccuracy: true}
                        );
                    }
                } else {
                    // METTRE EN PAUSE
                    isRunning = false;
                    btn.innerText = "Reprendre";
                    btn.style.background = "linear-gradient(45deg, var(--primary), #ff7b00)";
                    
                    clearInterval(runTimer);
                    // On sauvegarde précieusement les secondes écoulées dans la mémoire
                    elapsedTime = Date.now() - runStartTime;
                    
                    if(watchId) navigator.geolocation.clearWatch(watchId);
                }
            }

            function updatePosition(position) {
                const lat = position.coords.latitude;
                const lng = position.coords.longitude;
                const currentPos = L.latLng(lat, lng);
                
                if(!userMarker) {
                    userMarker = L.circleMarker(currentPos, {color: '#0088ff', fillOpacity: 1, radius: 8}).addTo(map);
                } else {
                    userMarker.setLatLng(currentPos);
                }
                map.setView(currentPos, 16); 

                if(lastPos) {
                    let d = lastPos.distanceTo(currentPos); 
                    if(d > 2 && d < 100) { 
                        totalDistance += d / 1000;
                        lastPos = currentPos;
                    }
                } else {
                    lastPos = currentPos;
                }
            }

            function updateDashboard() {
                let diff = Date.now() - runStartTime;
                let s = Math.floor((diff / 1000) % 60).toString().padStart(2, '0');
                let m = Math.floor((diff / (1000 * 60)) % 60).toString().padStart(2, '0');
                let h = Math.floor((diff / (1000 * 60 * 60)) % 24).toString().padStart(2, '0');
                
                document.getElementById('run-time').innerText = `${h}:${m}:${s}`;
                document.getElementById('run-dist').innerText = totalDistance.toFixed(2);
                
                if(totalDistance > 0.05) {
                    let pace = (diff / 1000 / 60) / totalDistance; 
                    let paceM = Math.floor(pace);
                    let paceS = Math.floor((pace - paceM) * 60).toString().padStart(2, '0');
                    document.getElementById('run-pace').innerText = `${paceM}:${paceS}`;
                }
            }

            function saveRun() {
                if (isRunning) toggleRun(); // Met en pause si ce n'est pas déjà fait
                
                let nom = prompt("Génial ! Donne un nom à cette course :");
                if(!nom) nom = "Course du " + new Date().toLocaleDateString();
                
                let runData = {
                    id: Date.now(),
                    name: nom,
                    date: new Date().toLocaleDateString(),
                    time: document.getElementById('run-time').innerText,
                    distance: document.getElementById('run-dist').innerText,
                    pace: document.getElementById('run-pace').innerText
                };
                
                let history = JSON.parse(localStorage.getItem('starva_runs') || '[]');
                history.unshift(runData);
                localStorage.setItem('starva_runs', JSON.stringify(history));
                
                // Réinitialisation de toutes les données du chrono
                totalDistance = 0;
                lastPos = null;
                runTimer = 0;
                elapsedTime = 0; // IMPORTANT : On remet la mémoire à zéro pour la prochaine course
                
                document.getElementById('run-time').innerText = "00:00:00";
                document.getElementById('run-dist').innerText = "0.00";
                document.getElementById('run-pace').innerText = "--:--";
                document.getElementById('btn-start').innerText = "Commencer la course";
                document.getElementById('btn-save').style.display = "none";
                document.getElementById('route-info').style.display = "none";
                
                document.querySelectorAll('.nav-item')[2].click();
            }

            function loadHistory() {
                let history = JSON.parse(localStorage.getItem('starva_runs') || '[]');
                let container = document.getElementById('history-container');
                container.innerHTML = "";
                
                if(history.length === 0) {
                    container.innerHTML = "<p style='text-align:center; color:var(--text-muted);'>Aucune course enregistrée.</p>";
                    return;
                }
                
                history.forEach(run => {
                    let card = document.createElement('div');
                    card.className = "history-card";
                    card.innerHTML = `
                        <div class="history-title">${run.name}</div>
                        <div class="history-stats">
                            <span>📅 ${run.date}</span>
                            <span>⏱️ ${run.time}</span>
                        </div>
                        <div class="history-stats">
                            <span>📏 ${run.distance} km</span>
                            <span>⚡ ${run.pace} /km</span>
                        </div>
                    `;
                    container.appendChild(card);
                });
            }
        </script>
    </body>
    </html>
    """ 