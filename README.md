# Docker & YAFS — Déploiement, Placement & Évaluation Edge–Fog–Cloud

**Cas d'utilisation (Smart Farming) :** *Colliers solaires intelligents pour bétail* — Projet pratique combinant **conteneurisation Docker** (placement sur Edge Gateway / Fog / Cloud, cgroups, isolation réseau, Alpine, `tc netem`, résilience) et **simulation YAFS** calibrée sur les mesures réelles des conteneurs.

> **Document pratique complet :** [Projet_Docker_YAFS_Edge_Fog_Cloud.pdf](Projet_Docker_YAFS_Edge_Fog_Cloud.pdf)  
> **Présentation animée (browser) :** [presentation.html](presentation.html)

---

## 1. Architecture Docker (4 services, 3 réseaux isolés)

```text
[collar-sensor]  --(UDP 25B, net_sensor_edge)-->  [edge-gateway]
  0.20 CPU / 64m (Alpine)                          0.25 CPU / 128m (Alpine)
                                                        |
                                   (MQTT QoS 0/1 over LAN, net_edge_fog)
                                                        v
[cloud-analytics] <--(HTTP POST batch, WAN net_fog_cloud)-- [fog-farm-hub + Mosquitto :1883]
  1.00 CPU / 512m (Slim)                                      0.50 CPU / 256m (Slim)
  -> /results/metrics.csv                                     -> SQLite volume /data/fog_farm.db
                                                              -> Dashboard http://localhost:8000 (SSE temps réel)
```

| Conteneur | Image de base | Réseaux | CPU | RAM | Santé / Persistance |
|---|---|---|---:|---:|---|
| `collar-sensor` | `python:3.11-alpine` | `net_sensor_edge` | `0.20` | `64m` | Simule `NUM_COLLARS` trames BLE 25 o |
| `edge-gateway` | `python:3.11-alpine` | `net_sensor_edge`, `net_edge_fog` | `0.25` | `128m` | Attend `fog-farm-hub` healthy |
| `fog-farm-hub` | `python:3.11-slim` + `mosquitto` | `net_edge_fog`, `net_fog_cloud` | `0.50` | `256m` | `healthcheck` `:8000/api/health`, alertes temps réel (MQTT QoS 1 + SSE `/api/alerts/stream`), volume `fog_data:/data` |
| `cloud-analytics` | `python:3.11-slim` | `net_fog_cloud` | `1.00` | `512m` | Cloud Analytics Hub (`:5002`), `healthcheck` `:5002/health`, bind `./results:/results` |

---

## 2. Partie 1 du Projet : Déploiement & Expérimentations Docker

```bash
cd livestock-edge-fog-yafs
cp .env.example .env
docker compose up --build -d
```

- **Dashboard local Fog (temps réel) :** `http://localhost:8000`
- **Cloud Analytics Hub (historique troupeau & métriques) :** `http://localhost:5002`
- **Tailles d'images (Alpine vs Slim) & temps pull WAN 5 Mbps :** `./scripts/docker_benchmark.sh images`
- **Isolation réseau (namespaces/bridges) :** `./scripts/docker_benchmark.sh isolation`
- **Coupure réseau WAN uniquement (`net_fog_cloud`) — Edge $\rightarrow$ Fog reste actif :**
  ```bash
  ./scripts/docker_benchmark.sh wan-cut      # Coupe uniquement Fog <-> Cloud (Edge->Fog reste live sur :8000)
  ./scripts/docker_benchmark.sh wan-restore  # Rétablit Fog <-> Cloud (resynchronisation auto)
  ./scripts/docker_benchmark.sh resilience   # Test automatisé complet
  ```
- **Capture CPU/RAM cgroups (`docker stats`) :** `./scripts/docker_benchmark.sh stats 12 5`
- **Charge forte (`NUM_COLLARS=40`) :**
  ```bash
  NUM_COLLARS=40 SEND_INTERVAL_SEC=0.2 docker compose up -d --force-recreate collar-sensor
  docker stats --no-stream
  ```
- **Émulation réseau rural `tc netem` ([docker-compose.netem.yml](docker-compose.netem.yml)) :**
  ```bash
  cp results/metrics.csv results/metrics_baseline.csv
  docker compose -f docker-compose.yml -f docker-compose.netem.yml up --build -d
  docker exec livestock-cloud-analytics truncate -s 0 /results/metrics.csv
  ./scripts/netem_control.sh preset rural
  sleep 45
  cp results/metrics.csv results/metrics_rural.csv
  ./scripts/netem_control.sh clear
  python3 scripts/summarize_docker_metrics.py results/metrics_baseline.csv results/metrics_rural.csv
  ```

---

## 3. Partie 2 du Projet : Pont Docker $\rightarrow$ YAFS & Évaluation du Placement

```bash
# 1. Exporter les mesures réelles Docker vers YAFS
python3 scripts/summarize_docker_metrics.py results/metrics_baseline.csv --export-yafs yafs_sim/calibrated_params.json

# 2. Exécuter les 4 scénarios de placement (A: Cloud-only, B: Fog, C: Edge-Fog-Cloud, D: Stress 10x)
python3 yafs_sim/run_scenarios.py --params-json yafs_sim/calibrated_params.json --output-dir results/yafs

# 3. Générer le rapport comparatif et les graphiques
python3 yafs_sim/plot_results.py --input-dir results/yafs
cat results/yafs/comparison_report.md
```

---

## 4. Tests & Arrêt

```bash
python3 -m unittest discover -s tests -v
docker compose down
```
