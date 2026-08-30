from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
import osmnx as ox
import networkx as nx
import random
import requests
import time

app = FastAPI(title="Starva App")

# Bouclier anti-blocage indispensable pour le cloud
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Variables globales initialisées à vide pour ne pas faire planter le démarrage
G_BASE = None
NOEUD_DEPART = None
rayon_actuel = 3000
POINT_DEPART = (44.823, -0.445)

def initialiser_carte_si_besoin(rayon_cible=3000):
    global G_BASE, NOEUD_DEPART, rayon_actuel
    if G_BASE is None:
        print(f"Premier démarrage : Téléchargement initial de la carte ({rayon_cible}m)...")
        G_BASE = ox.graph_from_point(POINT_DEPART, dist=rayon_cible, network_type='walk')
        NOEUD_DEPART = ox.nearest_nodes(G_BASE, POINT_DEPART[1], POINT_DEPART[0])
        rayon_actuel = rayon_cible

print("Serveur prêt et démarré à l'instant !")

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
                return d_plus
    except:
        pass

    locations = "|".join([f"{lat},{lon}" for lat, lon in zip(lats, lons)])
    url_topo = f"https://api.opentopodata.org/v1/mapzen?locations={locations}"
    try:
        rep = requests.get(url_topo, timeout=5)
        if rep.status_code == 200:
            data = rep.json()
            if 'results' in data:
                elevs = [res['elevation'] for res in data['results'] if res['elevation'] is not None]
                d_plus = sum(max(0, elevs[i] - elevs[i-1]) for i in range(1, len(elevs)))
                return d_plus
    except:
        pass
    return 0

@app.get("/api/generer")
def api_generer(distance: int = 5000, denivele: int = 80, preference: str = "hybride"):
    global G_BASE, NOEUD_DEPART, rayon_actuel
    debut = time.time()
    
    # Sécurité : on charge la carte au premier appel si ce n'est pas déjà fait
    rayon_necessaire = max(3000, int((distance / 2) + 500))
    initialiser_carte_si_besoin(rayon_necessaire)
    
    if rayon_necessaire > rayon_actuel:
        try:
            print(f"Mise à jour de la zone ({rayon_necessaire}m)...")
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
            
        time.sleep(0.5)

    if meilleur_chemin: return meilleur_chemin
    return {"status": "error"}

@app.get("/", response_class=HTMLResponse)
def root():
    return "<h1>Serveur Starva en ligne !</h1>"