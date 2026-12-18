# EA Map – APIM (mappa prodotti → API → backend) – Design tecnico

> Branch: `feature/ea-apim` (backend e frontend) · Stato: **approvato il 18/12/2026, implementato** (fasi 1–3) · 18/12/2026
>
> Obiettivo: portare nel Hub la mappa **prodotti → API → servizio backend** degli APIM pagoPA
> (dev, uat, prod), ricavata dal codice e confrontata con la configurazione deployata, come
> nuova funzione della EA Map che si aggiorna da sola e non modifica nulla dell'esistente.

---

## 1. Da dove parte

Un collega ha scritto uno strumento locale, `apim-map`, che genera un HTML con i dati dentro
(`mappa-apim-pagopa.html`, dati del 17/12/2026). Funziona dal suo Mac con `az login`, VPN e
contesti `kubectl`, legge 75 repository elencati a mano in `repos.txt` e produce una fotografia.

Di quello strumento questo design **riusa la logica** e **non riusa il modo di eseguirlo**:

| Parte di `apim-map` | Nel Hub |
|---|---|
| `hclexpr.py`, `tfmodel.py`: valutatore Terraform (var, locals, `count`/`for_each`, moduli, `data`, `templatefile()`, funzioni comuni, segnaposto `{{az:tipo:nome}}` per i valori noti solo dopo l'apply) | Portati, con accesso ai file astratto (i file arrivano da GitHub, non da un clone) |
| `extract.py`: prodotti, API, policy di API e operazione, `product_api`, `backend`, analisi delle policy XML, classificazione dei backend | Portato come funzioni pure, con test |
| `helm_index.py`: host e path degli ingress dai `values-<env>.yaml` | Portato |
| `collect_apim.py`: lettura dell'APIM via ARM, in sola lettura | Portato, con la workload identity del Hub al posto di `az` CLI (fase 3) |
| `merge_live.py`: confronto codice ↔ deployato, fonti, differenze | Portato, calcolato alla lettura |
| `site/index.html`: diagramma a tre colonne, tabella, dettaglio | Riscritto in React nella EA Map |
| `repos.txt` | **Non portato**: i repository si ricavano dai componenti della EA Map |
| `REPO_DOMAIN`, `DOMAIN_ALIAS`, `EXTRA_DOMAINS` | **Non portati**: il dominio si ricava dalla gerarchia della EA Map |
| `k8s_index.py` e lettura dei cluster AKS | **Fuori perimetro** (§11) |
| JSON unico rigenerato a ogni giro | **Non portato**: dati in tabelle, aggiornati da job periodici |

Lo strumento del collega non ha test: i test si scrivono durante il port (§12).

## 2. Vincolo: l'esistente non cambia

La funzione è **additiva**. Elenco di ciò che non si modifica:

| Esistente | Garanzia |
|---|---|
| Sync EA (`app/services/ea/sync/*`, task `sync_ea`, `ea_sync_runs`, `ea_repo_snapshots`, `ea_changes`) | Nessuna modifica. La mappa APIM ha job, lock, esecuzioni e snapshot propri |
| `ea_nodes`, `ea_edges`, `ea_qa_signals`, `ea_doc_links`, `ea_infra_resources`, `ea_infra_links` | Solo lettura, mai scrittura |
| Parser della vista Infrastruttura (`app/services/ea/infra/*`) | Nessuna modifica. Il valutatore portato vive nel nuovo pacchetto; l'unificazione dei due valutatori è una decisione futura separata |
| `URL_MAP` e regole di `sync/rules.py` | Nessuna modifica |
| Viste, scheda e API della EA Map | Identiche finché il flag `ea_apim` è spento |

File condivisi che ricevono una modifica **solo additiva**:

| File | Modifica |
|---|---|
| `app/core/features.py` | voce `ea_apim` nel catalogo e in `DEFAULT_DISABLED_FEATURES` |
| `app/api/v1/router.py` | `include_router` del nuovo router |
| `app/tasks/__init__.py` | import del nuovo modulo di task (senza, il worker non lo registra) |
| `app/tasks/schedule.py` | due voci del beat |
| `app/models/__init__.py` (se serve alla registrazione) | import dei nuovi modelli |
| `app/config.py` | impostazioni `EA_APIM_*` con default che lasciano tutto spento |
| `pyproject.toml` | `azure-identity` (solo fase 3) |
| frontend `EaMapView.tsx`, `EaNodeDrawer.tsx`, tipo `EaView` | tab e sezione mostrate solo con il flag acceso |

Criterio di accettazione: con il flag spento la suite di test esistente (backend e frontend)
passa senza modificare nessun test, e la risposta di `GET /api/v1/ea/kb` è identica.

## 3. Architettura

```
app/services/ea/apim/
  hcl.py             valutatore di espressioni, file letti da un FileSet (da hclexpr.py)
  tfmodel.py         modulo Terraform valutato per ambiente (da tfmodel.py)
  extract.py         stack → prodotti, API, policy, backend (da extract.py)
  policy.py          analyse_policy, classify (da extract.py, condivise con il live)
  helm.py            values-<env>.yaml → indice ingress (da helm_index.py)
  model.py           estratti di tutti i repo → modello del codice per ambiente (da build_data.py)
  collect.py         job "codice": sceglie i repo, legge, estrae, maschera, salva
  live.py            job "live": lettura ARM degli APIM (da collect_apim.py)
  merge.py           codice + live → vista con fonti e differenze (da merge_live.py, senza AKS)
  link.py            servizio → componente, API → componenti, area
  view.py            lettura per le API, con cache del confronto
  mask.py            IP e GUID mascherati prima del salvataggio
  runs.py            esecuzioni, lock, stato della feature
  config.py          ambienti, versione dell'estrattore, lock
app/api/v1/ea_apim.py, app/schemas/ea_apim.py, app/models/ea_apim.py
app/tasks/sync_ea_apim.py
alembic/versions/0055_ea_apim.py
tests/test_ea_apim.py
```

Due flussi indipendenti, ognuno con il suo job:

- **codice** (settimanale + "Aggiorna"): GitHub → estrazione per repo → modello del codice per ambiente;
- **live** (giornaliero + "Aggiorna", fase 3): ARM → modello deployato per ambiente.

La vista che arriva al frontend unisce i due modelli più recenti al momento della richiesta.
Le differenze non si salvano: sono sempre calcolate sui dati più freschi delle due fonti.

## 4. Fonti del codice

**Repository letti**, ricavati a ogni esecuzione e non da una lista scritta a mano:

1. `pagopa-infra`: ogni cartella `src/domains/*` con `*.tf` che citano `api_management`;
2. i repository dei componenti della EA Map (`ea_nodes` di tipo `component`, l'id è il nome del
   repo) che hanno una cartella con `*.tf` e una sottocartella `env/` (tipicamente `infra/`), o
   un `helm/values-<env>.yaml`.

Un microservizio nuovo entra da solo appena la sync EA lo aggiunge alla mappa. Un repo con API
ma non ancora in mappa fa comparire le sue API come "solo live" (come oggi nello strumento),
finché non entra in mappa.

**File letti** con il client GitHub della sync EA (`sync/sources.py`, usato in sola lettura,
stesse credenziali): albero del repo, poi in blocco via GraphQL

- `*.tf` delle cartelle con `env/`, `env/*/terraform.tfvars`;
- `helm/**/values-<env>.yaml` e `Chart.yaml`;
- i file richiesti da `templatefile()`/`file()`: dopo una prima valutazione `files.py` raccoglie
  i percorsi mancanti, anche fuori dallo stack (es. `aca-app` usa una policy di `gps-app`), li
  scarica e rivaluta. Massimo due giri; un file ancora mancante rende la policy sconosciuta,
  non l'esecuzione fallita.

**Incrementale**: un repo si rilegge solo se `head_sha` o `EXTRACTOR_VERSION` sono cambiati
rispetto a `ea_apim_repo_snapshots`. Primo giro ≈ 2 chiamate per repo; a regime poche decine.

**Ambienti**: per ogni stack si usa `env/{weu,itn,,neu}-<env>/terraform.tfvars`, come nello
strumento. Uno stack senza tfvars per un ambiente non esiste in quell'ambiente.

## 5. Estrazione

Riprende `extract.py` senza cambiare le regole, così il confronto con il risultato dello
strumento (§12) è possibile:

- **prodotti**: modulo `api_management_product` o `azurerm_api_management_product`;
- **API**: modulo `api_management_api` o `azurerm_api_management_api`, per istanza
  (`count`/`for_each`); scartate quelle con path `TODO` (template non toccato);
- **legami API ↔ prodotto**: `product_ids` del modulo e `azurerm_api_management_product_api`;
- **policy**: `xml_content` e `api_operation_policies` del modulo,
  `azurerm_api_management_api_policy`, `azurerm_api_management_api_operation_policy`;
- **backend di un'API**: `service_url`, `base-url` di `set-backend-service` (anche dentro
  espressioni `@(...)` e via `set-variable`), `backend-id` risolto su
  `azurerm_api_management_backend`; più backend → `multi-backend`;
- **flag**: `conditional`, `dynamic`, `mock`, `rewrite`; **chiamate laterali**: `send-request`;
- **classificazione** del backend: AKS (host `*.internal.*`), App Service, Function,
  Container App, storage/CDN, altro APIM, IP, esterno, named value, mock, non risolto;
- **AKS ↔ Helm**: `(host, primo segmento del path)` cercato nell'indice dei values Helm
  dell'ambiente; trovato → "verificato su Helm", con repo, chart, namespace, immagine e tag.

Estratto salvato per repo e per ambiente: prodotti, API, target, file di origine con il commit.

## 6. Collegamento alla EA Map

Calcolato alla lettura (`link.py`), **mai scritto in `ea_nodes`/`ea_edges`**:

- **servizio AKS → componente**: il repo dei values Helm che hanno verificato l'ingress è l'id
  del componente. È un collegamento esatto, senza euristiche sui nomi. App Service e Function
  restano senza collegamento;
- **API → componenti**: i componenti dei servizi che chiama, più il componente nel cui repo
  (`infra/`) è definita;
- **area e prodotto**: quelli del primo componente dell'API. Un'API di `pagopa-infra` senza
  componente prende l'area più frequente tra le API collegate della stessa cartella di dominio
  (indicato come "dedotta dalla cartella"); altrimenti nessuna area. Un prodotto APIM prende
  l'area più frequente delle sue API. Nessuna tabella di alias da mantenere.

Usare questi collegamenti per proporre legami nella mappa principale o sostituire `URL_MAP` è
**fuori da questo design**: se servirà, passerà dalla coda di Revisione con un design a parte.

## 7. Configurazione deployata (fase 3)

`live.py`, da `collect_apim.py`:

- autenticazione con `azure-identity` (`DefaultAzureCredential` → workload identity del pod);
- per ogni ambiente configurato: named value (i segreti e quelli su Key Vault **senza valore**),
  backend, API correnti con operazioni e policy (`format=rawxml`), prodotti con le loro API,
  policy globale. Solo GET, API ARM `2022-08-01`, retry su 429/5xx come nello strumento;
- risultato salvato in `ea_apim_models` (sorgente `live`), dopo il mascheramento (§9).

Prerequisito esterno: ruolo **Reader** dell'identità del Hub sui tre APIM
(`pagopa-{d,u,p}-apim`). Finché manca, `EA_APIM_LIVE_ENABLED=false`: il job non parte e la vista
mostra solo il codice, dicendolo.

## 8. Confronto codice ↔ deployato

`merge.py` riprende `merge_live.py`: abbinamento delle API per nome e poi per path + versione,
risoluzione dei named value, `serviceUrl` ignorato se una policy a livello di API imposta il
backend o se è un segnaposto `localhost`, fonti (`terraform`, `helm`, `live`) su API, prodotti,
target e servizi, elenco delle differenze (API solo codice/solo live, backend diversi, prodotti
diversi, path diverso, pubblicazione diversa, definizione duplicata).

Differenza rispetto allo strumento, verificata sui dati reali: un blocco
`data "azurerm_api_management_api"` non è una definizione. Lo strumento lo contava come una
seconda API, da cui le note "API definita più volte", "Nel prodotto … solo nel deployato" e
"Backend solo nel deployato" su 13 API per ambiente (le API del Nodo referenziate da `fdr-app`,
`bizevents-common`, `cruscotto-common`, `nodo-secret`, `selfcare-app`, `pagopa-mbd-service`). Nel
Hub il riferimento viene unito all'API che ha lo stesso nome, o `nome-versione` come l'ID con cui
l'APIM salva le API versionate: le policy che aggiunge (per esempio le operazioni FdR sulle API
del Nodo) diventano backend definiti nel codice, con il file di origine. Un riferimento ambiguo
o senza definizione resta un'API a sé.

Il risultato si tiene in cache in memoria per `(env, aggiornamento codice, aggiornamento live)`.

## 9. Dati sensibili

Stessa regola della vista Infrastruttura (`DESIGN-infra.md` §4):

- named value segreti o su Key Vault: mai letti; un controllo blocca il salvataggio se un valore
  segreto compare nei dati (come in `aggiorna.sh`);
- IP e GUID: mascherati **prima del salvataggio**. Un IP diventa `ip#<hash corto>`: le API che
  puntano allo stesso indirizzo restano raggruppate, l'indirizzo non è visibile;
- subscription ID: solo in configurazione (`EA_APIM_TARGETS`), mai nei dati né nelle risposte;
- tfvars non salvati, come oggi.

## 10. Modello dei dati (migrazione `0055_ea_apim`)

Solo tabelle nuove.

**`ea_apim_runs`**: `id` uuid, `kind` (`code` | `live`), `trigger` (`beat` | `manual`),
`triggered_by`, `started_at`, `finished_at`, `status` (`running` | `success` | `partial` |
`failed`), `stats` jsonb (repo letti/saltati/in errore, API per ambiente, chiamate ARM),
`error`.

**`ea_apim_repo_snapshots`**: `repo` PK, `head_sha`, `extractor_version`, `extracted` jsonb
(per ambiente), `errors` jsonb, `fetched_at`.

**`ea_apim_models`**: PK `(env, source)` con `source` in `code` | `live`, `data` jsonb,
`versions` jsonb (commit per repo per il codice, nome APIM e data per il live), `run_id`,
`updated_at`.

Volumi: circa 250 API per ambiente, il live con le policy grezze qualche MB per ambiente.
Si salvano anche le policy grezze del live, così un miglioramento dell'analisi vale senza
rileggere Azure.

## 11. Fuori perimetro

- **Cluster AKS live** (ingress, pod, immagini deployate): i cluster sono privati e l'unica via
  senza VPN, `aks command invoke`, richiede un permesso di esecuzione. Il confronto
  immagine Helm ↔ deployata non c'è.
- Scrittura nella mappa principale e sostituzione di `URL_MAP` (§6).
- Unificazione del valutatore Terraform con quello della vista Infrastruttura (§2).

## 12. Job, API, permessi

**Task Celery** (`app/tasks/sync_ea_apim.py`), con lock advisory propri: **674** per il codice e **675** per il live (669–673 sono già usati da SANP Health, flaky e status page):

| Task | Beat | Note |
|---|---|---|
| `sync_ea_apim_code` | lunedì 05:17 UTC (dopo la sync EA delle 04:17) | non fa nulla se il flag è spento |
| `sync_ea_apim_live` | ogni giorno 05:47 UTC | non fa nulla se il flag o `EA_APIM_LIVE_ENABLED` sono spenti |

Una run ferma da più di due ore viene chiusa come fallita alla successiva, come nella sync EA.

**API** (`/api/v1/ea/apim`), che rispondono `404` se la feature `ea_apim` è spenta:

| Metodo | Path | Permesso | Descrizione |
|---|---|---|---|
| GET | `?env=dev\|uat\|prod` | `view:ea_map` | Vista unita: API, prodotti, servizi, fonti, differenze, date e commit delle due fonti |
| GET | `/components/{node_id}?env=` | `view:ea_map` | API e prodotti che espongono un componente |
| POST | `/sync` `{kind}` | `sync:trigger` | Esecuzione manuale; `409` se in corso |
| GET | `/runs` | `view:ea_map` | Ultime esecuzioni per tipo |

Come nel resto del Hub, i permessi sono applicati dal frontend (`DESIGN.md` §2).

**Feature**: `ea_apim` ("EA Map · APIM"), spenta di default, attivabile da
Settings Utenti → Funzionalità. Non ha una rotta propria: il frontend la usa solo per la
tab e la sezione della scheda, quindi l'accesso a `/ea-map` non cambia.

## 13. Frontend

```
src/types/ea-apim.ts
src/hooks/useEaApim.ts                   TanStack Query su /ea/apim, flag, sync
src/lib/ea-map/apim.ts (+ test)          filtri, ordinamento delle tre colonne, evidenziazione, cifre
src/lib/ea-map/graph.ts                  vista "apim" nel routing: #apim, #m-<p:|a:|s:id>
src/components/ea-map/
  EaApim.tsx (+ test)                    tab: filtri, cifre, grafo a tre colonne (SVG) | tabella, dettaglio
  ea-apim.module.css
  EaGuide.tsx                            sezione "APIM" della Guida
```

- Tab "APIM" in `EaMapView`, aggiunta alla lista solo con il flag acceso;
- sezione "Esposto da APIM" nella scheda componente (`EaNodeDrawer`), solo con il flag acceso:
  le API (path e versione, ambienti nel tooltip), che si aprono nel tab APIM;
- dal dettaglio di un servizio AKS collegato si apre il componente della mappa, e viceversa;
- stile del Hub (token, componenti) al posto di quello dello strumento; stessi contenuti:
  fonti, bordo tratteggiato per "solo live", segno per le differenze, link a Terraform e Helm.

## 14. Test e verifica

- **Unitari** su `policy.py` (casi reali: espressioni `@(...)`, `set-variable`, `choose`,
  mock, `backend-id`), `classify`, valutatore (`templatefile`, `for_each`, `count`, moduli,
  `data`), `helm.py`, `merge.py` (abbinamento, `serviceUrl` ignorato, named value), `link.py`.
- **Confronto con lo strumento** (eseguito il 18/12/2026): estrazione del codice del Hub su
  `pagopa-infra` al commit `84311b9` e sui 73 repository di `repos.txt` leggibili, contro i dati
  della mappa del 17/12. Prima della correzione del §8: stesse API (219/221/186), stessi prodotti
  (128/122/104), stessi target e file di policy; unica eccezione 2 API UAT dove due named value
  con lo stesso valore erano stati uniti dal confronto col live dello strumento. Dopo la
  correzione: 13 API in meno per ambiente, tutte riferimenti `data` uniti alla loro API.
- **Non regressione**: suite esistenti di backend e frontend verdi senza modifiche; con flag
  spento nessuna nuova tab, nessuna nuova sezione, nessun job attivo.
- Lint, type check e test di entrambi i repo prima di ogni consegna.

## 15. Fasi

| Fase | Backend | Frontend | Prerequisiti |
|---|---|---|---|
| 1 – Codice | Port di valutatore ed estrazione, `files.py`, `collect.py`, `link.py`, `merge.py` senza live, tabelle, task, API, test e confronto | – | – |
| 2 – Vista | – | Tab "APIM", sezione nella scheda, test | fase 1 |
| 3 – Live | `live.py` con `azure-identity`, task giornaliero, differenze | Fonti e differenze visibili | ruolo Reader sui 3 APIM per l'identità del Hub UAT |

Ogni fase passa da Cristiano prima di commit e push.

## 16. Decisioni

| # | Tema | Decisione | Data |
|---|---|---|---|
| 1 | Quale istanza del Hub legge gli APIM live | L'istanza **UAT** del Hub legge i tre APIM (dev, uat, prod): la sua identità riceve il ruolo Reader sui tre. Le istanze dev e prod non leggono il live (`EA_APIM_LIVE_ENABLED=false`) | 18/12/2026 |
| 2 | Rapporto con lo strumento `apim-map` | La logica viene dallo strumento del collega, citato nella PR; il collega viene avvisato prima. La versione di riferimento è quella del Hub: le correzioni si fanno qui, lo script resta uno strumento suo senza obbligo di allineamento | 18/12/2026 |
| 3 | Nome della tab | **"APIM"**; la feature è "EA Map · APIM" | 18/12/2026 |
