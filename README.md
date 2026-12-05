# Due diligence de startups de IA: sistema multi-agente de grado de producción

Entrega final de AI Engineering (Coderhouse). Un fondo de inversión pide por API el análisis de una startup. Un **supervisor** reparte el trabajo entre tres agentes ReAct: un **investigador** que busca en el data room con **RAG híbrido**, un **analista** que calcula con herramientas y un **crítico** que audita. Un **validador** controla el cierre. Si la recomendación compromete capital, el grafo se detiene con `interrupt()` hasta que el comité decide. La API (FastAPI) **solo encola en Redis y responde en milisegundos**. Un **worker** async corre el grafo de LangGraph con **`AsyncRedisSaver`**, así que un análisis sobrevive a la caída de cualquier proceso y se retoma desde su último checkpoint. Cada ejecución es una traza en **LangSmith** con su árbol de spans, los documentos que recuperó el RAG, los tokens y el costo. Todo el I/O es async y cada frontera (API, herramientas, estado del grafo y configuración) tiene un contrato Pydantic.

```bash
./run.sh                      # Linux, macOS o Git Bash: venv + dependencias + ingesta a Pinecone + API + worker
docker compose up --build     # alternativa con Docker: Redis 8 + ingesta + API + worker
```

| Startup (data room ficticio) | Sector | Qué tiene que encontrar el sistema | Resultado en la carga final |
|---|---|---|---|
| VozActiva | Agentes de voz | MRR inflado con pilotos, margen sin voz ni telefonía, runway con un préstamo sin firmar | NO AVANZAR, emitida sin pausa |
| Contralia | Legaltech | Una startup sana | AVANZAR A COMITÉ, aprobada por el comité |
| Aula Viva | Edtech | Datos insuficientes: tiene que abstenerse | SIN RECOMENDACIÓN, emitida sin pausa |
| Anamnesis | Salud digital | Métricas medianas | PROFUNDIZAR, aprobada por el comité |
| Lupa Code | Herramientas para desarrolladores | Margen declarado que oculta créditos promocionales del LLM que vencen | PROFUNDIZAR, aprobada por el comité |

**Contenido:**
[Rúbrica y evidencia](#rúbrica-y-evidencia) ·
[Cumplimiento de la consigna](#cumplimiento-de-la-consigna) ·
[Arquitectura](#arquitectura) ·
[Grafo de agentes](#grafo-de-agentes) ·
[Decisiones de arquitectura](#decisiones-de-arquitectura) ·
[RAG híbrido](#rag-híbrido) ·
[Async y contratos Pydantic](#async-y-contratos-pydantic) ·
[Persistencia](#persistencia-checkpointer-y-estado-de-los-jobs) ·
[Human-in-the-loop](#human-in-the-loop-selectivo) ·
[Observabilidad](#observabilidad) ·
[Pruebas de punta a punta](#pruebas-de-punta-a-punta) ·
[Instalación](#instalación) ·
[Uso de la API](#uso-de-la-api) ·
[Tests](#tests) ·
[Errores](#errores-y-cómo-reaccionar) ·
[Limitaciones](#limitaciones-conocidas)

## Rúbrica y evidencia

| Criterio de la rúbrica (peso) | Dónde está implementado | Cómo verificarlo |
|---|---|---|
| **Arquitectura y Coherencia del Sistema (30 %)**: LLM + RAG + agentes en un flujo | [due_diligence/rag/](due_diligence/rag/): recuperador híbrido BM25 + Pinecone. [due_diligence/agents/](due_diligence/agents/): supervisor y especialistas. [app/graph.py](app/graph.py): el grafo completo con triage y aprobación | [Diagrama del grafo](#grafo-de-agentes); [carga de 5 análisis](#carga-5-análisis-concurrentes) por la API; [spans del retriever](screenshots/final/04_span_retriever_rag.png) dentro de cada traza |
| **Robustez Técnica: Asincronía y Validación (25 %)** | [Tabla de I/O async](#todo-el-io-es-async); contratos en [app/schemas.py](app/schemas.py) (salida de la API), [app/hitl.py](app/hitl.py) y [app/main.py](app/main.py) (entrada), [agents/comun.py](due_diligence/agents/comun.py) y los `*Input` de cada agente (herramientas) | [tests/test_api.py](tests/test_api.py) (contratos de salida y OpenAPI), [tests/test_herramientas.py](tests/test_herramientas.py) (salida de cada herramienta), carga concurrente sin degradación |
| **Persistencia y Observabilidad (20 %)** | `AsyncRedisSaver` con `thread_id = job_id` ([app/graph.py](app/graph.py)); LangSmith con raíz `@traceable` y spans `retriever` ([app/observability.py](app/observability.py), [recuperador.py](due_diligence/rag/recuperador.py)) | [Prueba de reinicio](#reinicio-el-worker-muere-a-mitad-del-análisis); [8 capturas](#capturas-de-langsmith-screenshotsfinal) de las 5 pruebas y sus trazas |
| **Documentación y Despliegue (15 %)** | Este README, [run.sh](run.sh), [run.ps1](run.ps1), [docker-compose.yml](docker-compose.yml) | [Instalación](#instalación) con un comando; **prueba de clon limpio** del repo público con [run.sh](evidencia/final/clon-limpio-run-sh.log) y con [run.ps1](evidencia/final/clon-limpio-run-ps1.log) |
| **Configuración de Entorno y Estándares de Código (10 %)** | Python ≥ 3.12 en [pyproject.toml](pyproject.toml) y verificado por `run.sh` y `run.ps1`; dependencias en [requirements.txt](requirements.txt) con las **versiones exactas probadas** en [constraints.txt](constraints.txt); linter `ruff` sin avisos; toda la configuración en `.env` ([.env.example](.env.example)) | Ningún ID de índice, modelo ni clave en el código: ver [Configuración](#configuración-env). Por qué fijar versiones: ver [Dependencias](#dependencias-reproducibles) |

### Cumplimiento de la consigna

| Pide la consigna | Cómo se cumple | Evidencia |
|---|---|---|
| **Integración de código**: la lógica de los módulos 6 y 7 en una estructura unificada | Un solo proyecto en capas: `app/` (API, worker, grafo con checkpointer, HITL, observabilidad) y `due_diligence/` (agentes, RAG, estado, dominio), con un solo `requirements.txt` | [Estructura](#estructura) |
| **Refactorización**: toda la comunicación con LLMs y bases de datos es async | LLM (`ainvoke`), embeddings, Pinecone (`PineconeAsyncio`), Redis (`redis.asyncio`), checkpoints (`AsyncRedisSaver`) y búsqueda web (`ainvoke`). Sin `requests` ni `time.sleep` | [Todo el I/O es async](#todo-el-io-es-async) |
| **Persistencia**: un checkpointer de LangGraph para no perder nada al reiniciar | `AsyncRedisSaver` con `thread_id = job_id`. El worker se mató a mitad del análisis y con el job en pausa, y en los dos casos el análisis siguió desde el checkpoint | [Reinicio](#reinicio-el-worker-muere-a-mitad-del-análisis) |
| **Validación**: Pydantic en todas las entradas y salidas de la API y de las herramientas | Entradas y salidas de los 7 endpoints, incluidos los eventos SSE y el informe en Markdown; salida de las 12 herramientas, y `args_schema` en las 11 que reciben argumentos | [Contratos en cada frontera](#contratos-en-cada-frontera), [test_api.py](tests/test_api.py), [test_herramientas.py](tests/test_herramientas.py) |
| **Observabilidad**: al menos 5 pruebas con trazas visibles en LangSmith o Arize Phoenix | 5 análisis concurrentes por la API, más las pruebas de reinicio, vencimiento y humo, trazados en LangSmith con el árbol de spans, los documentos del RAG, los tokens y el costo | [Pruebas de punta a punta](#pruebas-de-punta-a-punta), [capturas](#capturas-de-langsmith-screenshotsfinal) |
| **README** con un diagrama de flujo del grafo de agentes | Diagrama del grafo compilado, diagrama de los nodos y sus herramientas, y diagrama de arquitectura | [Grafo de agentes](#grafo-de-agentes), [Arquitectura](#arquitectura) |
| **Despliegue local** con una sola instrucción | `./run.sh` (o `run.ps1` en Windows) y `docker compose up --build`. `run.sh` y `run.ps1` se probaron desde un clon limpio del repo público | [Instalación](#instalación), logs del clon limpio con [run.sh](evidencia/final/clon-limpio-run-sh.log) y [run.ps1](evidencia/final/clon-limpio-run-ps1.log) |
| Evitar **hard-coding** de índices y modelos | Ningún ID de modelo, índice ni proyecto en el código: todo sale del `.env`, y si falta una variable el worker no arranca y dice cuál | [Configuración](#configuración-env), [.env.example](.env.example) |
| Evitar **llamadas síncronas** dentro de `async def` | Revisado en todo el código de `app/` y `due_diligence/`. Lo único síncrono es CPU en memoria (BM25, fórmulas) | [Todo el I/O es async](#todo-el-io-es-async) |
| Evitar la **falta de trazas** | Una traza por ejecución, con spans de nodos, LLM, herramientas y retriever | [Observabilidad](#observabilidad) |
| **Python 3.12+**, sin secretos en el repo | `requires-python = ">=3.12"` en [pyproject.toml](pyproject.toml), verificado por `run.sh` y `run.ps1`; imagen Docker con 3.13. El `.env` está en `.gitignore` y el historial no tiene claves | [Configuración](#configuración-env) |

**188 tests** offline, sin claves ni servicios externos. La salida está en [evidencia/final/tests.txt](evidencia/final/tests.txt).

## Arquitectura

```mermaid
flowchart LR
    C["Cliente / scripts/carga.py"] -- "POST /tasks → 202 + job_id" --> API["FastAPI<br/>app/main.py"]
    C -- "GET /tasks/{id} · /eventos (SSE) · /informe" --> API
    H["Comité"] -- "POST /tasks/{id}/approve<br/>X-API-Key" --> API
    API -- "estado + cola en un MULTI" --> R[("Redis 8<br/>jobs · cola · checkpoints")]
    W["Worker async<br/>app/worker.py"] -- "BLMOVE cola → procesando" --> R
    W -- "AsyncRedisSaver<br/>thread_id = job_id" --> R
    W --> G["Grafo LangGraph<br/>supervisor + 3 agentes ReAct"]
    G -- "ainvoke" --> LLM["Gemini 3.5 Flash-Lite<br/>respaldo 3.1 Flash-Lite"]
    G -- "herramientas de búsqueda" --> RAG["Recuperador híbrido<br/>RRF 0,2 / 0,8"]
    RAG --> BM25["BM25 en memoria"]
    RAG -- "query async" --> PC[("Pinecone serverless<br/>120 vectores · 768 d")]
    RAG -- "aembed_query" --> EMB["gemini-embedding-001"]
    I["scripts/ingestar.py<br/>(idempotente)"] -- "upsert solo lo que cambió" --> PC
    W -- "trazas: nodos, LLM, retriever,<br/>herramientas, tokens, costo" --> LS["LangSmith"]
```

Hay tres procesos y ninguno comparte memoria con otro: la **API**, el **worker** y la **ingesta**, que corre una vez antes del worker. Todo el estado vive en Redis (jobs, cola y checkpoints) y en Pinecone (vectores), así que cualquier proceso se puede matar y volver a levantar.

## Grafo de agentes

El grafo compilado. La salida de `grafo.get_graph().draw_mermaid()` está en [docs/grafo.mmd](docs/grafo.mmd); acá tiene las mismas aristas, con etiquetas para leerlo mejor. Las flechas punteadas son aristas condicionales:

```mermaid
graph TD;
    __start__([__start__]) --> supervisor;
    supervisor -.-> investigador & analista & critico & validador;
    investigador --> supervisor;
    analista --> supervisor;
    critico --> supervisor;
    validador -. "rechaza el cierre" .-> supervisor;
    validador -. "aprueba" .-> informe;
    informe --> triage;
    triage -. "crítico" .-> aprobacion;
    triage -. "no crítico" .-> cierre;
    aprobacion -. "otra_vuelta" .-> supervisor;
    aprobacion -. "aprobar / rechazar" .-> cierre;
    cierre --> __end__([__end__]);
```

Qué hay dentro de cada nodo: las herramientas de cada agente y dónde entra el RAG.

```mermaid
flowchart TB
    SUP{"supervisor<br/>código: el orden natural<br/>LLM: correcciones, rechazos y otra vuelta"}
    subgraph INV["investigador (ReAct)"]
        i1["leer_documento"]
        i2["buscar_en_data_room"]
        i3["buscar_mercado<br/>(Tavily opcional)"]
        i4["registrar_metricas<br/>(cita literal anclada)"]
        i5["registrar_hallazgos"]
    end
    subgraph ANA["analista (ReAct)"]
        a1["calcular_costo_llm"]
        a2["calcular_unit_economics"]
        a3["estimar_tamano_mercado"]
        a4["calcular_scoring"]
    end
    subgraph CRI["crítico (ReAct)"]
        c1["contrastar_metricas"]
        c2["buscar_evidencia"]
        c3["registrar_observaciones<br/>(red flags y correcciones)"]
    end
    RAG[("RecuperadorHibrido.buscar()<br/>BM25 + Pinecone → RRF<br/>filtro por ámbito: startup · mercado · fondo")]
    VAL["validador<br/>misma rúbrica que el supervisor"]
    SUP -- "Command(goto)" --> INV & ANA & CRI
    INV & ANA & CRI -- "parcela Pydantic<br/>(Investigacion · Analisis · Critica)" --> SUP
    i2 & i3 & c2 --> RAG
    SUP -- "finalizar" --> VAL
    VAL -- "rechazo + motivo" --> SUP
    VAL -- "aprobada" --> INF["informe → triage → aprobacion (interrupt) → cierre"]
```

- **Delegación.** El supervisor delega con `Command(goto=...)` y consulta al LLM, con salida estructurada (`DecisionSupervisor`), cada vez que hay información que pesar: correcciones del crítico, un rechazo del validador o un pedido del comité. Los pasos que no requieren criterio, como pedir el análisis después de la investigación, los resuelve una guarda de código, así no se gasta una llamada en una decisión que ya se conoce.
- **Corrección de errores.** El crítico emite correcciones dirigidas a un agente, y el supervisor se las devuelve. Las herramientas devuelven los errores como datos (`{"error", "sugerencia"}`) y el agente se corrige en la ronda siguiente. El validador rechaza un cierre prematuro y devuelve el control al supervisor.
- **El recorrido completo, en real.** [scripts/demo_validador.py](scripts/demo_validador.py) (y la sección 7 de [demo.ipynb](demo.ipynb)) fuerza un cierre prematuro reemplazando solo las tres primeras decisiones del supervisor; todo lo demás es el sistema real. Corrida del 2026-12-03 con VozActiva ([log](evidencia/final/demo-validador.log)): supervisor → investigador → analista → `finalizar` sin crítica → **validador: rechazada (falta la crítica)** → el supervisor, ya con Gemini, lee el rechazo y delega al crítico (4 red flags altas) → validador aprueba → pausa → el comité aprueba. 15 llamadas, USD 0,026.
- **Aislamiento.** Cada especialista escribe solo su parcela del estado y recibe un contexto mínimo (`EntradaInvestigador`, `EntradaAnalista` y `EntradaCritico`), no el estado completo.

## Decisiones de arquitectura

| # | Decisión | Alternativa descartada | Por qué |
|---|---|---|---|
| 1 | La API encola en Redis y un **worker aparte** corre el grafo | `BackgroundTasks` de FastAPI, o correr el grafo en el request | Un análisis tarda de 1 a 5 minutos. Dentro del proceso de la API, un reinicio pierde el trabajo y no hay control de concurrencia. Con la cola, la API responde en ~400 ms con 5 POST simultáneos |
| 2 | **Redis** como único almacén de estado: jobs, cola y checkpoints | Postgres para los checkpoints y Redis para la cola | Una sola dependencia de infraestructura. A cambio exige Redis 8 o Redis Stack (Search + JSON), y el worker lo verifica al arrancar |
| 3 | **Cola confiable** con `BLMOVE` hacia `dd:procesando` | `BLPOP` | Con `BLPOP`, si el worker muere después de tomar el mensaje, el job se pierde. Con `BLMOVE` la entrega es *at-least-once*: el próximo worker recupera el mensaje y el grafo retoma desde el checkpoint, así que no repite los nodos terminados |
| 4 | `thread_id = job_id` | Un hilo por ejecución | Las ejecuciones de un análisis (la inicial, cada reanudación y las retomas tras una caída) comparten el hilo, y LangSmith las agrupa en la vista *Threads* |
| 5 | **Supervisor híbrido**: el LLM decide lo ambiguo y el código resuelve lo predecible | El LLM en cada paso | Con el supervisor clásico, que consulta al LLM en cada paso, el LLM eligió el orden natural en todas las decisiones del camino feliz, y eso costaba de 4 a 6 llamadas por análisis sin cambiar ningún resultado. Ahora esas decisiones las toma una guarda y el LLM interviene cuando hay correcciones, rechazos u otra vuelta del comité ([recorrido real](#grafo-de-agentes)). En la carga final los 5 casos siguieron el camino feliz, así que el supervisor no necesitó consultar al LLM: el total fue de 11,8 llamadas por análisis |
| 6 | **RAG híbrido** BM25 + Pinecone con RRF | Solo vectorial o solo BM25 | El vectorial resuelve las paráfrasis: el recall de BM25 en ese tipo de consulta es 0,615. BM25 aporta coincidencia exacta y es el **respaldo** si Pinecone falla. Los pesos se eligieron con un [barrido medido](#evaluación-y-elección-de-los-pesos) |
| 7 | **BM25 en memoria**, reconstruido al arrancar | Vectores *sparse* en Pinecone | El corpus tiene 120 fragmentos. Indexarlo en memoria es instantáneo, no agrega un índice que mantener y permite seguir funcionando sin Pinecone |
| 8 | Embeddings **gemini-embedding-001 a 768 dimensiones**, con `task_type` de consulta y de documento | 3072 dimensiones u OpenAI | Usa la misma clave que el LLM. El modelo está entrenado con Matryoshka (MRL), así que 768 dimensiones conservan casi toda la calidad con un cuarto del espacio. Dimensión y modelo quedan en el tag del índice y se verifican al abrirlo |
| 9 | **Ingesta separada e idempotente**, con una huella sha256 por fragmento | Embeber al arrancar el worker | El worker arranca sin gastar cuota de embeddings. La ingesta solo hace upsert de lo que cambió y borra lo obsoleto: la segunda corrida re-embebió 0 de 120 fragmentos |
| 10 | **HITL selectivo** con reglas de negocio | Pausar todo, o usar un `confidence` pedido al LLM | Pausar todo convierte el sistema en un formulario asistido. La confianza que declara el LLM no está calibrada. Las reglas son auditables y tienen tests |
| 11 | Una espera humana **vence a `expired` y se puede reabrir** | Esperar para siempre, o rechazar automáticamente al vencer | Un job no queda colgado sin que se note. Tampoco se toma una decisión de capital por falta de respuesta: el checkpoint se conserva y el comité puede decidir tarde |
| 12 | **Un worker** con un limitador de llamadas en memoria | Varios workers | El plan gratuito de Gemini permite 15 llamadas por minuto. Con un proceso, los análisis concurrentes comparten un solo balde: es *backpressure* deliberado. Para escalar, el limitador tiene que pasar a Redis |
| 13 | **LangSmith** | Arize Phoenix | Instrumenta LangGraph sin código extra, calcula el costo con la tabla de precios propia y agrupa por hilo. |
| 14 | **Contratos Pydantic en cada frontera** | Dicts libres | Un cambio de forma rompe un test en vez de confundir a un agente o a un cliente en producción. Detalle en [Async y contratos Pydantic](#async-y-contratos-pydantic) |

## RAG híbrido

**Corpus.** 120 fragmentos de Markdown con *front matter*: 5 data rooms, 6 informes de mercado y la tesis del fondo. Cada documento se parte por sus secciones `## `, sin solapamiento. Las secciones son cortas (de 10 a 73 palabras, con una mediana de 30) y cada una trata un solo tema, como el MRR, el equipo o el margen, así que una sección entera entra en un fragmento sin cortar una idea a la mitad. Por eso no hace falta el solapamiento entre fragmentos, que sirve cuando hay que cortar documentos largos en tramos de tamaño fijo. Además, partir por sección da ids estables, que el anclaje de citas necesita: si se edita el texto de una sección, la ingesta re-embebe solo ese fragmento. Cada fragmento lleva un `ambito` en la metadata: el id de la startup, `mercado` o `fondo`. Cada herramienta filtra por ámbito, tanto en BM25 como en Pinecone (`{"ambito": {"$in": [...]}}`), así el investigador de VozActiva nunca recupera el data room de otra startup. Los ids de fragmento, como `vozactiva/finanzas#2`, son los que los agentes citan como fuente, y el anclaje verifica que la cita aparezca literal en ese fragmento.

**Recuperación** ([recuperador.py](due_diligence/rag/recuperador.py)):

1. BM25 (rank-bm25, con un tokenizador en español) y Pinecone devuelven 10 candidatos cada uno, filtrados por ámbito.
2. **Reciprocal Rank Fusion** con pesos: `score(d) = Σ peso_i / (c + rango_i(d))`, con c = 60.
3. Se devuelven los 4 primeros, cada uno con `score_rrf` y `via` (`bm25`, `vectorial` o `ambas`).
4. Si Pinecone o los embeddings fallan, la búsqueda sigue con BM25 y marca `degradado: true`. El agente no se entera, y la traza y el log sí lo registran. En la carga final hubo **0 degradaciones**.

### Evaluación y elección de los pesos

[scripts/evaluar_rag.py](scripts/evaluar_rag.py) mide el índice real de Pinecone con un *golden set* de 18 consultas ([eval/golden_set.json](eval/golden_set.json)): 13 paráfrasis, que no repiten las palabras del documento, y 5 consultas exactas. Usa k = 4, el mismo que reciben los agentes. El detalle por consulta está en [evidencia/final/evaluacion_rag.json](evidencia/final/evaluacion_rag.json).

| Modo | Recall@4 | Hit@4 | MRR | Recall@4 en paráfrasis | Recall@4 en exactas |
|---|---|---|---|---|---|
| BM25 | 0,722 | 0,778 | 0,778 | 0,615 | 1,000 |
| Vectorial (Pinecone) | **0,972** | 1,000 | **1,000** | 0,962 | 1,000 |
| **Híbrido 0,2 / 0,8** (el elegido) | 0,944 | 1,000 | 0,972 | 0,923 | 1,000 |

Barrido del peso de BM25, con el peso vectorial igual a 1 menos el de BM25:

| Peso BM25 | 0,0 | 0,1 | **0,2** | 0,3 | 0,5 | 0,7 | 0,9 | 1,0 |
|---|---|---|---|---|---|---|---|---|
| Recall@4 | 0,972 | 0,944 | **0,944** | 0,944 | 0,944 | 0,944 | 0,944 | 0,778 |
| MRR | 1,000 | 0,972 | **0,972** | 0,944 | 0,917 | 0,875 | 0,856 | 0,806 |

**Lectura:**

- **El híbrido 0,2/0,8 queda a un fragmento del vectorial puro**: recupera 35 de 36. El que pierde es uno de los dos relevantes de "la directora de tecnología trabaja medio tiempo". A cambio, el sistema no depende de un solo servicio: si Pinecone falla, la búsqueda sigue con BM25.
- Con cualquier peso de BM25 entre 0,1 y 0,9 el recall queda en 0,944, y el MRR baja a medida que sube el peso de BM25. Por eso se eligió el peso mínimo de BM25 que todavía lo deja influir en el orden.
- **Por qué no 0/1.** Con peso 0, BM25 no participa y el sistema depende por completo de Pinecone. Con 0,2 el ranking conserva la señal léxica, que importa en las consultas con números y nombres propios, y el código de fusión queda ejercitado en cada búsqueda, no solo cuando Pinecone falla. En este golden set las 5 consultas exactas ya dan 1,0 con cualquier modo, así que esa ventaja no se llega a medir, y la diferencia entre 0,972 y 0,944 es una sola consulta. Ampliar el golden set con más consultas de números y nombres propios es el paso para ajustar el peso; si no aparece ganancia, se pasa a 0/1 y BM25 queda solo como respaldo.
- **c = 60** es el valor del paper original de RRF (Cormack et al., 2009). Con 10 candidatos por rama, c = 60 aplana la diferencia entre posiciones vecinas (1/61 contra 1/62), y los pesos son los que deciden. Un c chico haría que el primer resultado de cada rama domine sin importar los pesos.

## Async y contratos Pydantic

### Todo el I/O es async

| I/O | Cliente | Dónde |
|---|---|---|
| LLM (Gemini, con respaldo y reintentos) | `ainvoke` de LangChain, con `with_fallbacks` | [due_diligence/llm.py](due_diligence/llm.py), agentes |
| Embeddings | `aembed_query` / `aembed_documents` | [rag/vectorial.py](due_diligence/rag/vectorial.py) |
| Pinecone | `PineconeAsyncio` / `IndexAsyncio`, el cliente asyncio oficial sobre aiohttp | [rag/vectorial.py](due_diligence/rag/vectorial.py) |
| Redis: jobs y cola | `redis.asyncio`, con un pool compartido | [app/jobs.py](app/jobs.py), [app/main.py](app/main.py) |
| Checkpoints | `AsyncRedisSaver` | [app/graph.py](app/graph.py) |
| Búsqueda web (opcional) | `TavilySearch.ainvoke` | [busqueda_web.py](due_diligence/busqueda_web.py) |
| Progreso en vivo | `StreamingResponse` con un generador async (SSE) | [app/main.py](app/main.py) |

No hay `requests`, `time.sleep` ni clientes síncronos en código async: se revisó con un `grep`. Lo único síncrono es CPU en memoria: BM25 sobre 120 fragmentos, las fórmulas financieras y la lectura del corpus al arrancar. Las herramientas de los agentes son `async def` y awaitean el recuperador.

### Contratos en cada frontera

| Frontera | Entrada | Salida |
|---|---|---|
| **API** | `CrearTarea`, `PedidoAprobacion` (con límites de largo y un `Literal` de acciones) | `response_model` en cada endpoint JSON ([app/schemas.py](app/schemas.py)): `Health`, `TareaCreada`, `Job`, `JobDetalle` (con `Ejecucion`, `UsoLLM` y `Costo`) y `DecisionRegistrada`. Las dos salidas que no son JSON también se validan antes de salir: cada evento del SSE con `EventoProgreso`, `EventoEstado` o `EventoFin`, y el informe en Markdown con `Informe`. Un dato corrupto en Redis devuelve un error del servidor en vez de salir mal formado (hay tests que lo verifican) |
| **Herramientas** | `args_schema` (`BuscarInput`, `RegistrarMetricasInput`, `CostoLLMInput`, ...) en las 11 herramientas que reciben argumentos; la número 12, `contrastar_metricas`, no recibe ninguno | Modelos con `extra="forbid"` en [agents/comun.py](due_diligence/agents/comun.py): `ResultadoBusqueda`, `ResultadoMetricas`, `ResultadoHallazgos`, `ResultadoCalculo`, `ResultadoContraste`, `ResultadoObservaciones` y `ErrorHerramienta` |
| **Supervisor (LLM)** | – | `with_structured_output(DecisionSupervisor)` |
| **Estado del grafo** | Parcelas `Investigacion`, `Analisis`, `Critica`, `Validacion`, `Criticidad` y `RevisionHumana` | Registradas en el serializador de `AsyncRedisSaver` para que vuelvan como modelos, no como dicts, al retomar un hilo |
| **Configuración** | `AppSettings`, `DDSettings`, `LLMSettings`, `RAGSettings`: validan el `.env` al arrancar (por ejemplo, el modo híbrido exige `PINECONE_INDEX` y sus claves) | – |

## Persistencia: checkpointer y estado de los jobs

| Clave en Redis | Contenido |
|---|---|
| `dd:job:{id}` (hash) | Estado, fechas, recomendación, criticidad, pedido de aprobación, decisión, totales de llamadas, tokens, costo y latencia |
| `dd:jobs` (sorted set) | Índice por fecha de creación, para `GET /tasks` |
| `dd:cola`, `dd:procesando` (listas) | Cola confiable: mensajes `iniciar` o `reanudar` |
| `dd:esperando` (sorted set) | Jobs en `awaiting_approval` ordenados por la fecha de pausa, para el vencimiento |
| `dd:job:{id}:eventos`, `:informe`, `:ejecuciones` | Progreso nodo a nodo, informe en Markdown y detalle de cada ejecución: uso por agente y por modelo, costo por agente y segundos por nodo |
| `checkpoint:*`, `checkpoint_write:*` | Checkpoints de LangGraph (`AsyncRedisSaver`), un hilo por job |

**Garantías:**

- **Sin 404 fantasma.** `POST /tasks` crea el job en `pending` y lo encola en la misma transacción (`MULTI`).
- **Transiciones atómicas.** `transicion()` usa `WATCH/MULTI`: si llegan dos aprobaciones juntas, una pasa y la otra recibe 409. El sorted set `dd:esperando` se actualiza en el mismo `MULTI` que el estado.
- **Retoma tras una caída.** El worker recupera los mensajes de `dd:procesando` al arrancar. Si el hilo quedó a mitad de camino, continúa desde el próximo nodo del checkpoint y no repite los especialistas que ya terminaron.
- **Vencimiento.** Una tarea del worker revisa cada `HITL_BARRIDO_S` segundos los jobs que superaron `HITL_PLAZO_HORAS` (48 h por defecto) y los pasa a `expired`. El checkpoint se conserva, `POST /approve` acepta `awaiting_approval` y `expired`, y el worker descarta los mensajes de jobs que esperan una decisión.

```text
[pending] ─► [running] ─┬─(crítico)─► [awaiting_approval] ─(approve)─► [pending] ─► [running] ─┬─► [done]
                        │                    │                                                  └─► [rejected]
                        │                    └─(vence el plazo)─► [expired] ─(approve)─► [pending] ...
                        └─(no crítico: emisión automática)─────────────────────────────────────────► [done]
   cualquier excepción en running ─► [failed]
```

## Human-in-the-loop selectivo

El nodo `triage` aplica reglas de negocio determinísticas ([`evaluar_criticidad`](app/hitl.py)) sobre el informe ya armado:

| Situación | ¿Pausa? | Riesgo | Por qué |
|---|---|---|---|
| AVANZAR A COMITÉ o PROFUNDIZAR | Sí | alto | Compromete capital o avanza a una etapa más costosa |
| El comité ya pidió otra vuelta | Sí | alto | Quien intervino decide el cierre |
| Score a ±5 puntos de un umbral (50 o 70) | Sí | medio | Un solo dato cambia la banda |
| Validación aprobada con salvedades | Sí | medio | Falta información |
| NO AVANZAR lejos del umbral | No | bajo | Descarte claro |
| SIN RECOMENDACIÓN (abstención) | No | bajo | No hay decisión de capital que aprobar |

El payload de `interrupt()` (pregunta, recomendación, motivos, score, red flags altas y rondas restantes) aparece en `GET /tasks/{id}` dentro de `aprobacion`. Las decisiones posibles son las siguientes:

- **aprobar**: el job termina en `done`.
- **rechazar**: el comentario es obligatorio y el job termina en `rejected`.
- **otra_vuelta**: el comentario es obligatorio, con un máximo de 2 por análisis. El supervisor recibe el pedido, decide con el LLM qué especialista lo atiende, y el análisis vuelve a la pausa.

El nodo `aprobacion` no hace nada antes de `interrupt()`, porque LangGraph lo vuelve a ejecutar desde el principio al reanudar. El informe final registra quién decidió qué en cada pausa. Con `DD_HITL_MODO=siempre` todos los análisis pausan, lo que sirve para una demo.

## Observabilidad

- **Una traza por ejecución.** La raíz es `@traceable` en el worker, con metadata `job_id`, `thread_id`, `startup` y `tipo` (`iniciar` o `reanudar`). LangGraph instrumenta solo los nodos, las llamadas al LLM y las herramientas.
- **Spans de recuperación.** `recuperador_hibrido` se registra como `run_type="retriever"`: LangSmith muestra los documentos con su `score_rrf`, la vía (`bm25`, `vectorial` o `ambas`) y si la búsqueda se degradó.
- **Costo.** LangSmith calcula el costo con la tabla de precios cargada en *Settings → Model pricing*: 3.5 Flash-Lite a USD 0,30/2,50 por millón y 3.1 Flash-Lite a 0,25/1,50. El worker calcula además el costo propio **por agente y por modelo** en cada ejecución (`ejecuciones_detalle[].costo.por_agente` en `GET /tasks/{id}`).

### Capturas de LangSmith (`screenshots/final/`)

Proyecto `due-diligence-final`, capturado al cerrar las pruebas del 2026-12-03: 14 trazas de las 5 pruebas de carga, la de reinicio, la de vencimiento y la de humo, con 0 % de errores. Las corridas posteriores, como el clon limpio y el reinicio con el job en pausa, quedaron en el mismo proyecto y no están en estas capturas.

| Captura | Qué muestra |
|---|---|
| [01_trazas.png](screenshots/final/01_trazas.png) | Las trazas del proyecto, con estado, latencia, tokens y costo |
| [02_stats_latencia_costo.png](screenshots/final/02_stats_latencia_costo.png) | Estadísticas del proyecto: 14 trazas, 512 680 tokens, USD 0,19, 0 % de errores, 22 % de cache hit, latencia P50 74,8 s y P99 291,5 s |
| [03_traza_arbol.png](screenshots/final/03_traza_arbol.png) | Una traza abierta: el árbol de nodos, los agentes, las llamadas al LLM y las herramientas |
| [04_span_retriever_rag.png](screenshots/final/04_span_retriever_rag.png) | Un span `retriever` del RAG híbrido dentro de un agente |
| [05_span_retriever_documentos.png](screenshots/final/05_span_retriever_documentos.png) | Los documentos recuperados, con `score_rrf` y `via` |
| [06_threads_hitl.png](screenshots/final/06_threads_hitl.png) | La vista *Threads*: cada análisis agrupa su ejecución inicial y la reanudación después de la aprobación. Contralia tiene 3 turnos por la prueba de reinicio |
| [07_costos.png](screenshots/final/07_costos.png) | *Monitoring → Cost & Tokens*: costo total y costo por traza |
| [08_herramientas.png](screenshots/final/08_herramientas.png) | *Monitoring → Tools*: llamadas, latencia mediana y tasa de error por herramienta |

**El job en pausa, esperando al comité.** Las capturas de arriba son de análisis ya cerrados. El estado intermedio `awaiting_approval` queda registrado en dos pruebas de esta entrega. En la de [vencimiento](#vencimiento-de-la-espera-humana), [vencimiento-job-expired.json](evidencia/final/vencimiento-job-expired.json) es la respuesta de `GET /tasks/{id}` con el payload de `interrupt()`: pregunta, recomendación, nivel de riesgo, motivos de la pausa y acciones posibles. En la de [reinicio con el job en pausa](#reinicio-el-worker-muere-a-mitad-del-análisis), el job queda en `awaiting_approval` mientras el worker está caído. En LangSmith, la ejecución hasta la pausa y la reanudación quedan como turnos del mismo hilo ([06_threads_hitl.png](screenshots/final/06_threads_hitl.png)).

### Lectura del dashboard

- **Latencia.** El P50 de 74,8 s del panel mezcla dos poblaciones. Las trazas `iniciar` corren el análisis y tardan de 1,2 a 5 minutos según cuántos análisis compartan el límite por minuto. Las `reanudar` de un caso aprobado solo cierran el informe y tardan menos de 2 s. La latencia técnica se lee sobre las `iniciar`: en la carga, p50 = 275,7 s y p95 = 300,0 s. Con N = 5, el p95 coincide prácticamente con el máximo (301,8 s). `scripts/carga.py --repeticiones` repite la carga para medir percentiles con más corridas.
- **Dónde se va el tiempo.** El investigador ocupa el 39,7 % de los segundos de grafo, el analista el 35,0 % y el crítico el 24,3 %. Supervisor, validador, informe, triage, aprobación y cierre suman alrededor del 1 %: son determinísticos. Dentro de cada especialista, el tiempo es la espera del límite de 12 llamadas por minuto: un análisis que corre sin otros en paralelo tarda unos 80 s.
- **Dónde se va el costo.** El investigador consume el 50,0 % de los tokens y el 49,3 % del costo, porque recibe el data room completo de entrada. El crítico consume el 29,7 % de los tokens y el 26,2 % del costo, y el analista el 20,3 % y el 24,5 %. El analista pesa más en costo que en tokens porque genera más tokens de salida, que son 8 veces más caros. Es el candidato a optimizar: una caché explícita del data room subiría el 22 % de cache hit.
- **Herramientas.** `buscar_evidencia` del crítico es la más llamada. Ninguna herramienta tuvo errores de ejecución: los errores de negocio, como una cita que no ancla, vuelven como datos y no cuentan como error.

## Pruebas de punta a punta

Las pruebas corrieron el 2026-12-03 contra Redis Cloud 8, Pinecone serverless y LangSmith, con `gemini-3.5-flash-lite`. La variante de reinicio con el job en pausa corrió el 2026-12-04, con el código actual.

### Carga: 5 análisis concurrentes

```bash
python scripts/carga.py     # 5 POST simultáneos, uno por startup; el comité simulado aprueba las pausas
```

| Startup | Recomendación | ¿Crítico? | Cierre | Grafo | Llamadas al LLM | Costo |
|---|---|---|---|---|---|---|
| VozActiva | NO AVANZAR | no | emitida sin pausa | 301,8 s | 11 | USD 0,0212 |
| Contralia | AVANZAR A COMITÉ | sí | aprobada | 275,7 s | 14 | USD 0,0242 |
| Aula Viva | SIN RECOMENDACIÓN | no | emitida sin pausa | 269,9 s | 10 | USD 0,0156 |
| Anamnesis | PROFUNDIZAR | sí | aprobada | 220,8 s | 12 | USD 0,0218 |
| Lupa Code | PROFUNDIZAR | sí | aprobada | 292,7 s | 12 | USD 0,0218 |

| Métrica | p50 | p95 | Máximo |
|---|---|---|---|
| Respuesta del `POST /tasks` | 406,9 ms | 409,8 ms | 410,0 ms |
| Espera en cola | 2,0 s | 2,0 s | 2,0 s |
| Ejecución del grafo | 275,7 s | 300,0 s | 301,8 s |
| Total del cliente, con la aprobación | 288,1 s | 306,0 s | 306,5 s |

- **Los 5 terminaron en `done`** con el veredicto esperado para cada perfil. El triage mandó al comité los 3 que recomiendan avanzar y emitió solos el descarte y la abstención.
- **Costo:** USD 0,1046 en total, 0,0209 por análisis, con 59 llamadas (11,8 por análisis). Todo corrió en el modelo principal y no hubo degradaciones del RAG.
- **El POST no bloquea.** La API solo escribe en Redis, y los 400 ms son la ida y vuelta a Redis Cloud, que está en otra región. El pool de conexiones se precalienta al arrancar, así el primer POST no paga la conexión.

Salida completa en [evidencia/final/carga-5-salida.txt](evidencia/final/carga-5-salida.txt) y datos por job en [evidencia/final/carga-5-20261203-1602.json](evidencia/final/carga-5-20261203-1602.json).

### Reinicio: el worker muere a mitad del análisis

```bash
python scripts/prueba_reinicio.py --modo ejecucion   # mata el worker después del investigador
python scripts/prueba_reinicio.py                    # variante: lo mata con el job en pausa
```

Contralia: el worker 1 se mató con un *kill* después del investigador. El worker 2 recuperó el mensaje de `dd:procesando`, retomó en el analista sin repetir al investigador, llegó a la pausa y, después de la aprobación, cerró en **done / AVANZAR A COMITÉ / APROBADA**.

```text
investigador: v1: 21 métricas ancladas, 3 hallazgos            ← worker 1 (después, kill)
↻ se retoma desde el último checkpoint (próximo nodo: analista) ← worker 2
analista: v1: ... score 92,0 (avanzar a comité)
⏸ pausa → ▶ se reanuda con la decisión humana: aprobar → ■ AVANZAR A COMITÉ — aprobada por el comité
```

Evidencia: [evidencia/final/reinicio-ejecucion-salida.txt](evidencia/final/reinicio-ejecucion-salida.txt) y los logs de los dos workers. En LangSmith, el hilo de Contralia muestra 3 turnos: la traza del worker 1 queda en `pending` porque el proceso murió antes de cerrarla.

**Variante con el job en pausa** (2026-12-04, con Contralia): el job llegó a `awaiting_approval`, el worker 1 se mató con un *kill* y Redis conservó el job en ese estado con el worker caído. El worker 2 arrancó, recibió la aprobación y retomó el hilo desde el checkpoint, sin volver a correr ningún especialista: la reanudación tardó 5 segundos y cerró en **done / AVANZAR A COMITÉ / APROBADA**.

```text
Estado antes del corte: awaiting_approval · recomendación AVANZAR A COMITÉ
[worker 1] MATADO
Con el worker caído, Redis conserva el job en 'awaiting_approval' (1 ejecuciones registradas)
[worker 2] iniciado → Aprobado después del reinicio
Job a952ab2f: se reanuda el hilo desde el checkpoint de Redis con la decisión 'aprobar'
Job a952ab2f: AVANZAR A COMITÉ -> done (aprobada por el comité)
```

Evidencia: [reinicio-pausa-salida.txt](evidencia/final/reinicio-pausa-salida.txt), los logs de los dos workers ([worker 1](evidencia/final/reinicio-20261204-2031-pausa-worker1.log), [worker 2](evidencia/final/reinicio-20261204-2031-pausa-worker2.log)) y el job final con sus 2 ejecuciones ([reinicio-pausa-job-final.json](evidencia/final/reinicio-pausa-job-final.json)): 16 llamadas, USD 0,028.

### Vencimiento de la espera humana

Anamnesis con `HITL_PLAZO_HORAS=0.0167` (1 minuto): el job pausó, el barrido lo pasó a `expired` y quedó registrado en `vencio_en`. Después se reabrió con `POST /approve` y terminó en **done / APROBADA / PROFUNDIZAR**, retomando el mismo checkpoint.

```text
16:08:36 | WARNING | app.worker | Job fffda454: venció el plazo de aprobación (0.0167 h) -> expired
16:09:36 | INFO    | app.worker | Job fffda454: PROFUNDIZAR -> done (aprobada por el comité)
```

Evidencia: [vencimiento-job-expired.json](evidencia/final/vencimiento-job-expired.json), [vencimiento-job-final.json](evidencia/final/vencimiento-job-final.json) y [vencimiento-worker.log](evidencia/final/vencimiento-worker.log).

### Análisis local, sin API

`python scripts/analisis_local.py anamnesis` corre el grafo completo con el checkpointer en memoria. Se corrió después de agregar los contratos de salida de las herramientas para confirmar que los agentes leen bien el JSON validado: 15 llamadas, 0 rechazos del analista, un 503 del proveedor que atendió el modelo de respaldo, y PROFUNDIZAR con score 68. Evidencia: [humo-pydantic-salidas.log](evidencia/final/humo-pydantic-salidas.log) y [local-anamnesis.md](evidencia/final/local-anamnesis.md).

## Instalación

Requisitos:

- Python **3.12 o superior**.
- Un Redis **8 o Redis Stack**: el checkpointer usa Search y JSON. Redis Cloud gratis sirve, y Docker Compose lo levanta solo.
- Claves de Gemini, Pinecone (el plan Starter gratis alcanza) y LangSmith.

### Un comando

```bash
git clone <este repo> && cd <carpeta>
./run.sh            # la primera vez crea .env desde .env.example y se detiene: completá las claves y volvé a correrlo
```

`run.sh` hace lo siguiente:

1. Verifica Python ≥ 3.12 y el `.env`.
2. Crea `.venv` e instala `requirements.txt` con las versiones de `constraints.txt`, solo si alguno de los dos cambió.
3. Sincroniza el corpus con Pinecone. Crea el índice si no existe y no re-embebe lo que ya está.
4. Levanta la API en `http://localhost:8000/docs` y el worker. Ctrl+C detiene los dos.

**Probado desde cero** el 2026-12-04, con el código actual: `git clone` del repo público en una carpeta nueva, el `.env` y `./run.sh`. Creó el entorno, instaló las versiones exactas, verificó la ingesta (120 fragmentos, 0 re-embebidos) y levantó la API y el worker. Contra ese clon, `GET /health` respondió ok, el `POST /tasks` volvió 202 en 183 ms, un análisis real de VozActiva terminó en `done` / NO AVANZAR con 16 llamadas (USD 0,029), `/informe` devolvió el markdown, `/eventos` el stream SSE hasta `fin`, y `pytest` pasó 188 tests ([log](evidencia/final/clon-limpio-run-sh.log)).

En Windows sin Git Bash, lo mismo con `powershell -ExecutionPolicy Bypass -File .\run.ps1`. También se probó desde un clon limpio el 2026-12-04, con Windows PowerShell 5.1: creó el entorno, instaló, levantó la API y el worker, y un análisis real de VozActiva terminó en `done` / NO AVANZAR. En la segunda corrida reconoció la huella y no reinstaló ([log](evidencia/final/clon-limpio-run-ps1.log)). La huella es la misma que usa `run.sh`, así que se pueden alternar los dos scripts.

### Sin `run.sh`: entorno virtual a mano

Las dependencias se instalan siempre en un entorno virtual, nunca en el Python global:

```bash
python -m venv .venv
source .venv/bin/activate          # Windows (PowerShell): .venv\Scripts\Activate.ps1
pip install -r requirements.txt -c constraints.txt
pip install -r requirements-dev.txt   # solo para correr los tests
cp .env.example .env               # completar las claves
python scripts/ingestar.py         # una vez, o cuando cambia el corpus
uvicorn app.main:app --port 8000   # en una terminal
python -m app.worker               # en otra terminal, con el mismo venv activado
```

### Dependencias reproducibles

`requirements.txt` dice qué se instala, con versiones mínimas. [constraints.txt](constraints.txt) fija la versión exacta de cada paquete, incluidas las dependencias indirectas, tal como se probó el sistema de punta a punta. `run.sh`, `run.ps1` y el `Dockerfile` instalan con `pip install -r requirements.txt -c constraints.txt`.

Una instalación nueva del 2026-12-04 mostró por qué hace falta: había salido `opentelemetry-api` 1.46.0, una dependencia indirecta de FastAPI 0.165.1 que rompe su telemetría (`get_logger() takes 1 positional argument`). Con esa versión, el repo recién instalado respondía 500 en los endpoints. Las pruebas se habían hecho con la 1.45.3, que es la que fija `constraints.txt`, así que un clon instala siempre las versiones probadas.

**Con Docker:** `cp .env.example .env`, completar las claves y correr `docker compose up --build`. Levanta Redis 8 con AOF, corre el servicio `ingesta` y, cuando termina bien, arranca la API y el worker.

**Sin cuenta de Pinecone:** con `RAG_MODO=bm25` en el `.env`, los agentes buscan solo con BM25 y no hace falta ni Pinecone ni la ingesta.

### Configuración (`.env`)

Nada de lo que cambia entre entornos está en el código: ningún ID de modelo, de índice ni de proyecto. El modelo del LLM (`GEMINI_MODEL` u otro `*_MODEL`) es obligatorio, y en modo híbrido también el de embeddings (`EMBEDDINGS_MODEL`) y el índice de Pinecone (`PINECONE_INDEX`). Si falta alguno, el worker no arranca y el mensaje dice qué variable definir en el `.env`. Los precios por modelo para el costo propio están en un archivo de datos, [due_diligence/precios_modelos.json](due_diligence/precios_modelos.json), con su fuente y fecha.

| Variable | Para qué |
|---|---|
| `REDIS_URL`, `REDIS_PREFIJO` | Redis 8, Redis Stack o Redis Cloud |
| `API_KEY_APROBACION` | Clave del header `X-API-Key` para aprobar |
| `WORKER_CONCURRENCIA` | Jobs simultáneos del worker (5) |
| `HITL_PLAZO_HORAS`, `HITL_BARRIDO_S` | Vencimiento de la espera humana (48 h; 0 = nunca vence) y frecuencia del barrido |
| `RAG_MODO` | `hibrido` o `bm25` |
| `PINECONE_API_KEY`, `PINECONE_INDEX`, `PINECONE_NAMESPACE`, `PINECONE_CLOUD`, `PINECONE_REGION` | Índice vectorial |
| `EMBEDDINGS_PROVIDER`, `EMBEDDINGS_MODEL`, `EMBEDDINGS_DIM` | Embeddings: `gemini`, `gemini-embedding-001` y 768 |
| `RAG_PESO_BM25`, `RAG_PESO_VECTORIAL`, `RAG_RRF_C`, `RAG_CANDIDATOS` | Fusión: 0,2, 0,8, 60 y 10 |
| `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT` | Trazas |
| `LLM_PROVIDER`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_MODEL_RESPALDO` | LLM y respaldo (también hay `OPENAI_*` y `ANTHROPIC_*`) |
| `LLM_REQUESTS_PER_MINUTE`, `LLM_MAX_RETRIES`, `LLM_MAX_TOKENS`, `LLM_TIMEOUT` | Límite por minuto (12, debajo de los 15 del plan gratuito), reintentos, tokens y *timeout* |
| `LLM_TEMPERATURE`, `LLM_SAMPLING_FIJO`, `LLM_THINKING_LEVEL` | Opcionales. La temperatura se traduce según el proveedor, como muestra la [tabla de abajo](#temperatura-por-proveedor); `LLM_SAMPLING_FIJO=true` indica que el modelo no la acepta (Gemini 3). El nivel de razonamiento es `low`, `medium` o `high`, solo para Gemini 3, y si queda vacío no se envía |
| `PRECIOS_MODELOS_ARCHIVO` | Opcional: otra tabla de precios en lugar de `due_diligence/precios_modelos.json` |
| `DD_HITL_MODO`, `DD_HITL_MARGEN_AMBIGUEDAD`, `DD_MAX_RONDAS_HUMANAS`, `DD_MAX_*` | Reglas de la pausa humana y límites del orquestador |
| `TAVILY_API_KEY` | Opcional: búsqueda web del investigador. Sin clave, usa los informes de mercado locales |

#### Temperatura por proveedor

`LLM_TEMPERATURE` es la única perilla de *sampling*. No se expone `top_p`: con los modelos configurados en `.env.example` el *sampling* es fijo, así que una segunda perilla no cambiaría nada. [`parametros_sampling`](due_diligence/llm.py) traduce el valor así:

| Proveedor y modelo | Qué se envía | Por qué |
|---|---|---|
| OpenAI, Gemini 2.x | `temperature` tal cual, solo si está configurada | La API la acepta |
| Gemini 3.x, el configurado en `.env.example` (`LLM_SAMPLING_FIJO=true`) | Nada, con un aviso en el log | Google fijó el *sampling* desde 3.5 Flash-Lite |
| Anthropic (Claude Opus 4.7 en adelante, incluida la familia 5.5) | Nada, con un aviso en el log | La API responde 400 si se envía |

Cuando no se envía, el aviso deja claro que el valor se ignoró y no se pierde en silencio. En esos casos, la conducta de los agentes queda fijada por el *system prompt* y los contratos de las herramientas.

**Secretos.** El `.env` está en `.gitignore` y `.dockerignore`. La evidencia, las capturas y el notebook se revisaron para confirmar que no contienen claves. Las claves se leen como `SecretStr` y no aparecen en los logs.

## Uso de la API

| Método | Ruta | Respuesta (modelo) |
|---|---|---|
| GET | `/health` | `Health`: API, Redis, LangSmith y las startups disponibles |
| POST | `/tasks` `{"startup": "lupacode"}` | **202** `TareaCreada`, con `job_id` y links. 404 si la startup no existe |
| GET | `/tasks` | `list[Job]`: los últimos jobs |
| GET | `/tasks/{id}` | `JobDetalle`: estado, recomendación, criticidad, pedido de aprobación, uso, costo por agente, ejecuciones y eventos |
| GET | `/tasks/{id}/eventos` | Server-Sent Events con el progreso nodo a nodo. Termina en la pausa o al cerrar |
| GET | `/tasks/{id}/informe` | Informe en Markdown: preliminar en la pausa, final al cerrar |
| POST | `/tasks/{id}/approve` | **202** `DecisionRegistrada`. Body `{"decision": "aprobar" \| "rechazar" \| "otra_vuelta", "comentario", "aprobador"}`, con header `X-API-Key` |

```bash
curl -X POST localhost:8000/tasks -H "Content-Type: application/json" -d '{"startup": "lupacode"}'
curl -N localhost:8000/tasks/<job_id>/eventos       # progreso en vivo hasta la pausa
curl localhost:8000/tasks/<job_id>                  # awaiting_approval + "aprobacion": {...}
curl -X POST localhost:8000/tasks/<job_id>/approve -H "X-API-Key: <API_KEY_APROBACION>" \
     -H "Content-Type: application/json" -d '{"decision": "aprobar", "aprobador": "Ana (comité)"}'
```

En Windows conviene usar `/docs`, donde el botón *Authorize* carga la clave, o `httpx`: el `curl.exe` de PowerShell rompe las tildes del JSON. El notebook [demo.ipynb](demo.ipynb), ejecutado contra el sistema real, recorre el flujo: validaciones, un caso que se emite solo, uno crítico que pausa, otra vuelta pedida por el comité, aprobación, costo por agente y el rechazo del validador ante un cierre prematuro.

## Tests

```bash
pytest      # 188 tests, ~30 s, sin claves, sin Redis y sin Pinecone
ruff check  # linter (configurado en pyproject.toml para Python 3.12): 0 avisos; se instala aparte con pip install ruff
```

Usan el grafo, las herramientas, la API y el worker reales. Lo único falso es el LLM, que está guionado, Redis, que corre sobre `fakeredis`, y Pinecone, reemplazado por un índice en memoria con coseno.

| Archivo | Qué cubre |
|---|---|
| [test_rag.py](tests/test_rag.py) (11) | Fusión RRF y pesos, filtro por ámbito (sin mezclar data rooms), salida trazada con la vía de cada fragmento, degradación a BM25, caché de consultas, reintento ante 429 en la ingesta, validación de la configuración del modo híbrido |
| [test_api.py](tests/test_api.py) (16) | Encolado atómico, 404, 409, 422 y 401, límite de vueltas, SSE, reapertura de un job vencido, **contratos de salida** (también de los eventos SSE y del informe) y OpenAPI |
| [test_herramientas.py](tests/test_herramientas.py) (26) | Anclaje de citas, proveniencia de los cálculos, contraste del crítico, **salida de cada herramienta contra su modelo** |
| [test_worker.py](tests/test_worker.py) (10) | Ciclo con pausa, emisión automática, `failed`, duplicados, worker cancelado a mitad del análisis que otro retoma, corte de Redis, **vencimiento a `expired`** |
| [test_hitl.py](tests/test_hitl.py) (14) | Criterio de criticidad, pausa, aprobación, otra vuelta, rechazo |
| [test_graph.py](tests/test_graph.py), [test_supervisor*.py](tests/test_supervisor.py), [test_validation.py](tests/test_validation.py) (30) | Delegación, corrección del crítico, **cierre prematuro que el validador rechaza**, abstención por datos insuficientes, supervisor híbrido |
| [test_llm.py](tests/test_llm.py), [test_tracing.py](tests/test_tracing.py), [test_produccion.py](tests/test_produccion.py) (40) | Fábrica de modelos y respaldo, contador de tokens, costo por agente y por modelo, serializador de Redis |
| [test_finanzas.py](tests/test_finanzas.py), [test_corpus.py](tests/test_corpus.py), [test_informe.py](tests/test_informe.py) (41) | Fórmulas, corpus y BM25, informe |

`AsyncRedisSaver` necesita Redis Query Engine y no corre sobre `fakeredis`. Los checkpoints reales se validan contra Redis Cloud con las pruebas de punta a punta de arriba.

## Errores y cómo reaccionar

| Código o mensaje | Cuándo | Qué hacer |
|---|---|---|
| 404 | La startup o el job no existen | `GET /health` lista las startups |
| 409 `solo se decide en awaiting_approval o expired` | Se aprobó un job que no está esperando, o llegó una segunda decisión | Consultar el estado |
| 409 `Ya se pidieron 2 vueltas` | Se superó `DD_MAX_RONDAS_HUMANAS` | Aprobar o rechazar |
| 422 `el comentario es obligatorio` | Rechazo u otra vuelta sin comentario | Explicar el motivo |
| 401 / 503 en aprobar | Falta `X-API-Key`, la clave no coincide, o falta `API_KEY_APROBACION` en el `.env` | Revisar la clave |
| Job `failed`: `cupo DIARIO` | Se agotó la cuota diaria del modelo y del respaldo | Esperar al reinicio del cupo |
| Job `failed`: `error transitorio del proveedor` | El 503 o el 429 siguieron después del respaldo y los reintentos | Crear el job más tarde |
| Worker: `RAG: el índice '...' no existe` o `el namespace ... está vacío` | No se corrió la ingesta | `python scripts/ingestar.py` (o `./run.sh`) |
| Worker: `RAG: el índice '...' tiene dimensión ...` o `el índice se armó con '...'` | El índice se creó con otra dimensión u otro modelo de embeddings | Usar otro `PINECONE_INDEX` o borrar el índice |
| Worker: `Este Redis no tiene Redis Query Engine` | Redis sin Search y JSON | Redis 8, Redis Stack o Redis Cloud |
| Ingesta: `429` de embeddings | El plan gratis permite 100 embeddings por minuto | La ingesta espera lo que indica la API y reintenta sola |

## Estructura

```
app/                      # producción: API, worker, grafo con checkpointer, HITL y observabilidad
├── main.py               #   FastAPI (endpoints async con response_model)
├── schemas.py            #   contratos de salida de la API
├── worker.py             #   cola confiable -> grafo -> estados; barrido de vencimientos; costo por agente
├── graph.py              #   orquestador + AsyncRedisSaver + triage, aprobación y cierre
├── hitl.py, jobs.py, observability.py, config.py
due_diligence/            # dominio: el sistema multi-agente
├── rag/                  #   config, vectorial (Pinecone + embeddings), recuperador híbrido (RRF)
├── agents/               #   supervisor híbrido, investigador, analista, crítico, ReAct, contratos de herramientas
├── state.py              #   estado del grafo y parcelas Pydantic
├── corpus.py, lexico.py  #   corpus y BM25 en español
├── llm.py, tracing.py, costos.py, finanzas.py, validation.py, informe.py, ...
├── precios_modelos.json  #   precio por modelo para el costo propio (datos, no código)
└── data/                 #   5 data rooms, 6 informes de mercado y la tesis del fondo (ficticios)
scripts/                  # ingestar, evaluar_rag, carga, prueba_reinicio, analisis_local, demo_validador
eval/golden_set.json      # 18 consultas con sus fragmentos relevantes
tests/                    # 188 tests offline
evidencia/final/          # salidas de las pruebas de punta a punta
screenshots/final/        # capturas de LangSmith
run.sh, run.ps1, docker-compose.yml, Dockerfile, pyproject.toml, requirements.txt, constraints.txt, .env.example
```

## Modelos (IDs reales de cada API)

| Uso | Modelo | Variable | Verificado |
|---|---|---|---|
| LLM principal | `gemini-3.5-flash-lite` | `GEMINI_MODEL` | [Google AI](https://ai.google.dev/gemini-api/docs/models), 2026-11-05 |
| LLM de respaldo | `gemini-3.1-flash-lite` | `GEMINI_MODEL_RESPALDO` | Ídem |
| Embeddings | `gemini-embedding-001` (768 d) | `EMBEDDINGS_MODEL`, `EMBEDDINGS_DIM` | [Google AI, embeddings](https://ai.google.dev/gemini-api/docs/embeddings) |
| Alternativas configurables (cubiertas por los tests de la fábrica de modelos; las pruebas de punta a punta se hicieron con Gemini) | `gpt-4o-mini`, `claude-sonnet-5-5` | `OPENAI_MODEL`, `ANTHROPIC_MODEL` | 2026-11-05 |

## Limitaciones conocidas

- **Un solo worker** a propósito, por la cuota del plan gratuito. Para escalar horizontalmente, el limitador de llamadas tiene que pasar a Redis.
- **Golden set chico** (18 consultas). Alcanza para elegir entre modos, no para afinar pesos con precisión. Ver la [lectura de la evaluación](#evaluación-y-elección-de-los-pesos).
- **BM25 vive en memoria** en cada proceso que busca. Con un corpus de miles de documentos convendría usar vectores *sparse* en Pinecone o un índice léxico externo.
- La autenticación es una única clave para aprobar, sin usuarios ni roles. Quien aprueba se identifica con el campo `aprobador`.
- Las reglas del triage son auditables, pero sus umbrales hay que calibrarlos con el comité.
- El anclaje prueba que un número figura en la fuente, no que corresponda a la definición de la métrica.
- Las red flags cualitativas dependen del LLM del crítico. Las reglas de contraste determinísticas, como el margen declarado contra el calculado, sí son estables.
- El callback de LangChain escribe a veces en el log del worker `Error in LangChainTracer.on_llm_end callback: No indexed run ID`. No afecta las trazas: se verificó en LangSmith que esas llamadas quedan completas, con tokens y costo, y el proyecto tiene 0 % de errores.
