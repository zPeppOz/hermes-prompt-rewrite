# hermes-prompt-rewrite

`/rewrite` per Hermes: porta di [prompt-rewrite](https://github.com/zPeppOz/prompt-rewrite) (il plugin `/rewrite` di omp e Claude Code).

Prende una bozza di prompt, chiede prima la direzione (fino a 4 domande con opzioni consigliate, risposte con il pannello clarify della superficie) e restituisce la bozza riscritta in un prompt completo: obiettivo, contesto, scope e non-obiettivi, vincoli, deliverable, criteri di verifica.

## Come è fatto

Due side request sull'agente della sessione (`ctx.side_question`, capability `llm.side_question`):

1. **domande** — il modello legge bozza + conversazione e risponde con un JSON di domande;
2. **riscrittura** — rilegge bozza + decisioni e restituisce solo il prompt riscritto.

Il side turn è quello di `/btw`: stesso modello, stessa cache, tutta la conversazione (file, errori e decisioni già discussi), e **niente entra nel transcript**. Le domande arrivano nel pannello nativo della superficie (CLI, Desktop, gateway) via `ctx.ask_choice`; annullare una domanda lascia la bozza intatta.

File:

- `rewrite.py` — logica pura: i due prompt, il parsing delle domande, la pulizia dell'output (nessun import da Hermes, testabile a sé).
- `__init__.py` — adattatore: comando `/rewrite`, side request, `ask_choice`, prefill del composer CLI, `instructions` da config.
- `desktop/plugin.js` — metà Desktop: comando palette + `mod+alt+r` che legge la bozza dal composer, esegue il comando e riscrive il risultato nel composer.
- `tests/test_rewrite.py` — 27 test (`python3 tests/test_rewrite.py`), con un ctx finto.

## Installazione

```bash
ln -sfn ~/dev/hermes-prompt-rewrite ~/.hermes/plugins/prompt-rewrite
hermes plugins enable prompt-rewrite        # chiede il consenso per llm.side_question
```

Dopo ogni modifica al codice: `reload-plugins` nel gateway (il comando in CLI/Desktop gira lì), altrimenti resta caricata la versione precedente.

Metà Desktop (client Windows/macOS): copiare `desktop/plugin.js` in `<hermes home>/desktop-plugins/prompt-rewrite/plugin.js` e fare ⌘K → *Reload desktop plugins*.

## Uso

```
/rewrite <bozza>
```

Nella CLI il risultato viene stampato a fine comando. Nel Desktop, con la metà Desktop attiva, il risultato finisce **nel campo di input** (Ctrl+K → *Riscrivi la bozza* oppure `mod+alt+r`): si rilegge, si modifica e si invia con Invio.

Istruzioni personalizzate: `hermes plugins config prompt-rewrite`, chiave `instructions`; vengono aggiunte alle regole di default.

## Limiti

- **Prima di un turno niente side turn**: serve una sessione con almeno un turno concluso (`/rewrite` spiega cosa manca e non chiama il modello).
- **Il pannello clarify scade**: il timeout della clarify della CLI è 90 s per domanda; se scade, il comando si annulla e la bozza resta.
- **Una sola opzione per domanda**: `ask_choice` è a scelta singola, quindi `multi: true` non è supportato (il port di omp lo permette).
- **Bozza massima 2600 caratteri**: il prompt del side turn è limitato a 4096 caratteri dal lease.
- **CLI**: la riscrittura viene stampata, non messa nel campo di input (sulla CLI il comando gira nel processo del gateway, che non ha accesso al buffer di prompt_toolkit).