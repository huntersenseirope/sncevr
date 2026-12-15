# 📈 QuantTradingSystem

> 🇬🇧 English version: [README.md](README.md)

Sistema di trading quantitativo in Python 3.10+ con dashboard web (FastAPI),
strategie registrate per nome (**medie mobili**, predefinita, **RSI/MACD fuzzy** e **breakout dopo contrazione**), backtest vettorizzato
(Pandas/NumPy), paper broker e deploy automatico gratuito (0 €/mese) in due modi:
- **senza server**: dashboard su **GitHub Pages**, bot eseguito ogni ora da **GitHub Actions**,
  backtest calcolato nel browser con Pyodide;
- **con VM**: dashboard su GitHub Pages, bot e API sempre accesi su una **VM Oracle Cloud Always Free**,
  con un servizio **Render** gratuito di riserva (la dashboard passa da sola a Render e il bot gira lì a
  staffetta se la VM non risponde, vedi «2c. Riserva su Render»).

> ⚠️ Progetto a scopo didattico. Il broker di default è **simulato** (paper):
> nessun ordine reale viene inviato finché non si implementa un broker reale.

---

## Dashboard e backtest

Il grafico del backtest mostra l’intero periodo simulato, confronta la strategia con il benchmark Buy & Hold e indica operazioni e periodi in liquidità. La configurazione predefinita del bot usa dati crypto intraday e dimensiona le posizioni in percentuale.

La scheda del backtest mostra ciò che restituisce `/api/backtest` (uguale sul sito senza server):

- **Modulo**: simbolo, candele (`interval`), periodo, SMA breve e lunga; in «Opzioni avanzate»
  (richiudibile) capitale iniziale, commissione e slippage in bps, regola d'esecuzione («al close
  del segnale» serve solo per confronto), **quota investita** (`position_size_pct`, 100 all'apertura)
  e **stop loss, take profit e trailing stop** in % (`stop_loss_pct`, `take_profit_pct`,
  `trailing_pct`; vuoti = spenti, e allora non si mandano), **motore del backtest** (vettorizzato,
  predefinito, o a eventi) e **quantità fissa** (`trade_quantity`, unità comprate a ogni acquisto come
  `TRADE_QUANTITY` del bot; 0 o vuota = quota investita, > 0 solo con il motore a eventi). Motore e
  quantità vanno solo nella richiesta di `/api/backtest` e solo col motore a eventi: col predefinito
  la richiesta è quella di sempre, e **sensibilità ai costi e studi restano sempre vettorizzati**
  (lo dice anche la pagina). La quota va sempre: il backtest
  dell'apertura è a quota 100 con gli stop spenti, qualunque sia la configurazione del bot; per la
  quota del bot c'è «Usa la configurazione del bot». Prima la pagina non mandava la quota e, con
  il server, l'API usava `POSITION_SIZE_PCT` del bot: con un bot a 50 il backtest dell'apertura
  investiva il 50%, pur avvisando «il backtest il 100%», e con un bot a 0 dava 422. Con un bot a 100,
  e nel sito senza server (che usava sempre 100), l'apertura non cambia. Scelte le candele, i periodi che l'API rifiuterebbe non
  si possono scegliere (con `5m` oltre 60 giorni, con `1m` oltre 7, con `1h` oltre 2 anni) e il
  periodo passa al più lungo ammesso. La pagina manda sempre `interval` e `period` espliciti e gli
  altri parametri del modulo, uguali per `/api/backtest` e `/api/backtest/costs`. All'apertura
  propone SPY, candele giornaliere, 2 anni. Quando è la pagina a cambiare il periodo lo scrive
  sotto il modulo («Periodo portato a 60 giorni: è il massimo con candele da 5 minuti»).
- **Valori controllati nel browser** prima di chiedere il calcolo, con le stesse frasi in italiano
  con il server e nel sito senza server («Commissione (bps): scrivi un numero tra 0 e 500», «SMA
  breve deve essere minore di SMA lunga»): il campo sbagliato è segnato e la richiesta non parte.
  Nei numeri virgola e punto sono entrambi decimali (`5,5` parte come `5.5`); non c'è separatore
  delle migliaia, e `10.000` o `10,000` è rifiutato come ambiguo (si scrive `10000`) solo dove diecimila sta nel
  campo: nel capitale, o `1.000` nel take profit; nella quota o in uno stop `12.125` è dodici virgola
  qualcosa. I limiti nei messaggi sono scritti senza punto delle migliaia (`1000`), così si possono
  copiare nel campo. Quota e stop hanno i
  limiti dell'API: quota maggiore di 0 e al massimo 100, stop loss e trailing maggiori di 0 e minori
  di 100, take profit maggiore di 0 e al massimo 1000 («Stop loss (%): scrivi un numero maggiore di 0
  e minore di 100, oppure lascia il campo vuoto per spegnere lo stop loss»); con un errore in un campo
  di «Opzioni avanzate» il blocco si apre. Ciò che solo il calcolo può rifiutare (dati insufficienti,
  troppe barre) arriva dal server con il suo testo.
- **«Usa la configurazione del bot»**: porta nel modulo simbolo e parametri di `/api/status`
  (`params`, quota investita compresa; nel sito senza server da `state/status.json`), la strategia del
  bot con i suoi campi (`strategy`, `strategy_params`) e i suoi stop (`strategy_exits`) ed esegue il
  backtest. La quota è quella che il bot investe davvero (`POSITION_SIZE_PCT` limitata a 0–100);
  se il bot non investe (quota 0) resta quella del modulo e la riga lo dice; se compra una quantità
  fissa (`trade_quantity` > 0) il modulo passa al **motore a eventi** con quella quantità e la riga
  dice «Il bot compra una quantità fissa (2,5): il backtest usa il motore a eventi, con gli ordini veri
  del PaperBroker»; senza quantità fissa il motore torna vettorizzato e la quantità a 0. I numeri del bot entrano nel modulo con la virgola e tutte le cifre
  (`12,5`, `0,0000001`), mai in notazione esponenziale. Gli stop accesi nel bot (`STOP_LOSS_PCT`, `TAKE_PROFIT_PCT`,
  `TRAILING_PCT`) entrano nel modulo e la riga lo dice («Stop del bot caricati: stop loss 5% · take profit 10%»); quelli
  spenti si svuotano («Stop svuotati: stop spenti nel bot»); la lente si toglie («Lente tolta: il bot non la usa»). Se lo stato non è disponibile il pulsante è disattivato e la riga sotto dice perché; se il
  bot usa candele o un periodo che il backtest non ha (`2m`, `90m`, `3y`) il resto si carica ma il
  backtest non parte da solo. La riga dice cosa è stato caricato (anche quando lo stato ha solo
  alcuni parametri) e la quota se non è 100; torna neutra appena si tocca il modulo. Nel sito senza server lo
  snapshot dei prezzi è solo giornaliero: con le candele intraday del bot questo backtest gira su
  **dati simulati**, e la pagina lo dichiara.
- **A cosa si riferiscono i numeri**: «Risultati per SPY · candele 1d · periodo 2y · SMA 20/50 ·
  capitale 10.000 · commissione 5 bps · slippage 0 bps», con simbolo, candele e periodo presi dalla
  risposta e, se non è 100, « · quota investita 50%». Con almeno uno stop attivo una nota li elenca
  e dice «Nel bot valgono solo se impostati (STOP_LOSS_PCT, TAKE_PROFIT_PCT, TRAILING_PCT), dalla candela dopo
  quella dell'acquisto». È la riga che gli screen reader annunciano; al suo posto compare l'errore, con il
  testo del server così com'è (per esempio il motivo di un 422). Durante il calcolo il pulsante dice
  «Calcolo…» e non ne avvia un altro; se arrivano due risposte fuori ordine resta quella dell'ultimo
  backtest chiesto. Una richiesta senza risposta diventa un errore dopo 120 secondi (300 nel sito
  senza server mentre si carica Python) e il pulsante torna a funzionare. Dopo un errore non restano
  numeri, grafico o costi del backtest precedente.
- **Sagome di caricamento**: mentre aspettano, i riquadri delle metriche, i grafici, la tabella dei trade e
  quella dei costi del backtest e, al primo caricamento, stato, conto, log e pannello del bot mostrano blocchi grigi
  grandi come il loro contenuto (le misure del risultato precedente, se c'è; gli studi restano con il testo
  «Computing…»). Restano almeno 300 ms, così non lampeggiano; con «riduci movimento» non scorrono.
- **Dati simulati**: se `data_source` è `mock` (chiesto o di ripiego perché Yahoo non risponde:
  `assumptions.data_warning`) compare un avviso **rosso** «Dati simulati, non di mercato». Nel
  sito senza server il riquadro «Dati» riporta la data dello snapshot solo quando il calcolo l'ha usato.
- **Ipotesi del backtest** (riquadro richiudibile, chiuso all'apertura): fonte dei
  dati, periodo valutato e barre, dati usati dal … con il riscaldamento, regola d'esecuzione,
  commissione, slippage, quota investita (col vettorizzato una quantità fissa, `TRADE_QUANTITY`, non è
  modellata; col motore a eventi «quantità fissa 3 a ogni acquisto»), stop, annualizzazione (dal mercato
  o misurata dalle date), capitale, motore («backtest vettorizzato» o «backtest a eventi: ordini veri
  del PaperBroker, barra per barra come il bot») e
  **impronta SHA-256 dei dati** con il numero di barre: due backtest con la stessa impronta sono
  fatti sugli stessi dati. Le note sopra le metriche restano.
- **Storico dei backtest** (riquadro «Storico dei backtest (in questo browser)» sotto la
  sensibilità ai costi, chiuso all'apertura): ogni backtest riuscito **chiesto dalla persona** (pulsante «Esegui
  backtest» o «Usa la configurazione del bot»; non quello che parte da solo all'apertura della pagina, che dopo una
  ventina di visite spingerebbe fuori le prove fatte a mano) si salva **solo nel browser** (`localStorage`,
  chiave `qts_backtest_history_v1`; il server è pubblico, ha più utenti e poca memoria, e nel sito senza server non
  c'è). Una voce ha parametri (da `metrics.params`, più la quantità fissa se modellata), motore, simbolo, candele,
  periodo, fonte, ipotesi (periodo valutato, barre, riscaldamento, dati simulati, annualizzazione, impronta SHA-256),
  le metriche principali, il Buy & Hold e la curva in % dal capitale (2 decimali, al massimo 120 punti con il primo e
  l'ultimo). Al massimo 20 prove e 256 KB: le più vecchie si tolgono da sole; la stessa prova ripetuta (parametri,
  motore, simbolo, candele, periodo e impronta uguali) sostituisce la vecchia e va in cima, e se era spuntata resta
  spuntata. Un backtest fallito non si salva. Spuntando da 2 a 4 prove (dalla quarta le altre caselle si disattivano) compare il confronto: una tabella
  affiancata (metriche, Buy & Hold e scarto in punti, parametri, ipotesi; la prima colonna resta ferma quando si
  scorre, anche con i nomi dei gruppi) con gli avvisi «dati diversi» (impronte diverse: confronto non omogeneo) e
  «dati simulati», e un grafico con una linea per prova (colore e tratteggio diversi) e il Buy & Hold grigio
  tratteggiato per ogni impronta, periodo valutato, costi ed esecuzione (con riscaldamenti diversi le curve partono da
  date diverse, e il Buy & Hold paga commissione e slippage ed entra con la stessa regola della strategia: non si
  mescolano), sulle date di tutte le prove. «Togli le selezionate» e «Cancella tutto lo storico» chiedono conferma; dopo, il fuoco va al
  riepilogo che lo annuncia. L'origine `lorenzomp7.github.io` è condivisa da tutte le pagine Pages dell'account,
  quindi ciò che si rilegge non è fidato: ogni voce si ricostruisce campo per campo (numeri finiti, testi tagliati,
  nessuna chiave in più, `saved_at` solo nel formato ISO che scrive la pagina) e si mostra come testo; le voci
  scartate si contano («2 voci illeggibili scartate»). Se il browser nega `localStorage` o lo spazio non basta neanche dopo
  aver tolto le prove più vecchie, lo storico resta in memoria e la pagina dice «Storico non salvato in questo
  browser: resta solo finché la pagina è aperta»; un JSON illeggibile si scarta («Storico illeggibile: ricominciato
  da zero»). Le note «illeggibile», «voci scartate» e «spazio pieno» spariscono al primo salvataggio riuscito, e il
  conteggio delle voci scartate sostituisce quello della lettura precedente. «Cancella tutto lo storico» prova a
  togliere la chiave anche con lo storico in memoria: se il browser ora risponde si torna a salvare lì. Un errore dello storico non ferma mai backtest, costi e studi. Le altre schede aperte si aggiornano da
  sole (evento `storage`, ignorato quando lo storico è solo in memoria).
- **Comandi del bot**: il pulsante premuto si disattiva e dice cosa sta facendo («Ciclo in
  corso…») finché non arrivano la risposta e i dati aggiornati, e comunque per almeno 800 ms: un
  doppio tocco (anche a 150–300 ms, quando un ciclo mock ha già risposto) manda una richiesta sola. Gli
  altri pulsanti restano attivi: «Ferma» si può premere anche mentre un ciclo è in corso. «Esegui un
  ciclo» manda anche un header `Idempotency-Key` nuovo (un UUID, o 32 cifre esadecimali fuori da
  https/localhost): la stessa chiave entro 30 secondi dalla fine del ciclo non esegue un secondo ciclo
  e riceve la risposta del primo (anche un 502), pure se il primo è ancora in corso o se la richiesta
  che l'ha avviato è stata annullata (il ciclo continua sul server). Un 409 «ciclo già in esecuzione»
  libera la chiave. «Ferma» chiede
  conferma e dice le posizioni aperte dell'ultimo stato («Posizioni aperte nell'ultimo stato: SPY 10.
  Restano aperte…»): fermare il bot non le chiude. Nel sito senza server i comandi non ci sono.
- **Candele intraday**: note, asse e tooltip del grafico e tabella dei trade mostrano data e ora
  in **UTC**, come le dà l'API (`2026-11-27 13:35`; per SPY la seduta va dalle 14:30 alle 21:00
  UTC, 13:30–20:00 con l'ora legale di New York). La pagina lo scrive: «(ora UTC)» nella nota del periodo, «Ingresso (UTC)» e «Uscita (UTC)» nella
  tabella, «Ora UTC» sotto l'asse e nel tooltip. Non converte il fuso; un'ora con un offset diverso
  da zero lo mostra accanto (`09:30 -05:00`). Con candele giornaliere o più lunghe resta la sola data.
- **Stato del bot**: se l'ultimo BUY dovuto non è stato inviato compare «Ultimo ordine saltato» con
  il motivo (`last_signal.skipped`). La riga «Protezioni» riassume `risk` di `/api/status`: «spente»
  (null), oppure «attive» o «in pausa per drawdown (ancora 3 candele)» con drawdown attuale, soglia,
  pausa dopo una perdita e stop; «Nota delle protezioni» compare solo quando l'ultimo ciclo ha una
  `risk_note` (assente vale null). Nel riquadro Account «Avviso» dice perché il conto non è disponibile
  (`account.detail`, per esempio archivio illeggibile) e «Archivio» riassume `state_db`: spento con il
  motivo, oppure file, caricato o nuovo, scritture, scritture non riuscite con l'ultimo errore, sospeso.
- **Sito senza server**: se Python non si carica entro 300 secondi il tentativo dopo ne avvia un
  altro senza buttare il primo: si usa quello che arriva in fondo per primo, una volta sola.
- **Periodo valutato**: «Valutato dal … al …» con le barre di riscaldamento escluse (`start`, `end`,
  `warmup_bars`, `data_start`); il Buy & Hold del grafico è quello dell'API, sullo stesso periodo e capitale.
- **Regola d'esecuzione** usata (`params.execution`): i marker ▲ BUY e ▼ SELL sono sulla barra
  d'esecuzione. La barra d'uscita resta blu e nel tooltip è «uscita», non «liquidità»: lì l'equity
  si muove ancora. Con uno stop che scatta nella barra d'ingresso (`next_open`) BUY e SELL hanno la
  stessa data: un rombo ◆ verde bordato di rosso, e il tooltip elenca i due ordini. Un'uscita di
  stop, target o trailing dice il suo motivo («Posizione: uscita per stop loss», «Trade: SELL (stop
  loss)»), non «uscita all'apertura». Se il segnale cambia sull'ultima barra compare «Ordine in attesa» (`pending_order`).
- **Metriche, prima l'essenziale**: si vedono Rendimento %, Buy&Hold %, Max DD % e Trade;
  «Mostra altre 5 metriche» apre CAGR %, Sharpe, Volatilità annua %, Win rate % (con il suo
  intervallo al 95%) e Dati, e la scelta resta per i backtest dopo. «Trade» conta i trade completi,
  chiusi e aperti («5» con sotto «4 chiusi, 1 aperto»), come la tabella dei trade.
- **Rendimento netto e dettaglio dei costi**: il rendimento è netto di commissioni e
  slippage, e sotto lo dice con il lordo accanto («netto dei costi · lordo +3,10%»). «Mostra dettaglio
  costi» apre una tabella con lordo, commissioni, slippage e netto, in valuta e in % del capitale
  (`costs_breakdown` di `/api/backtest`, uguale nel sito senza server; aperta, resta aperta per i backtest
  dopo). Il dettaglio costa fino a due backtest in più (nessuno senza costi, uno senza slippage), quindi
  `/api/backtest` lo calcola **solo a richiesta**, con `costs_breakdown=true` (anche `static_api.backtest`);
  senza il parametro il campo è `null`. La pagina lo chiede quando si preme «Mostra dettaglio costi» e, finché
  il riquadro resta aperto, insieme a ogni backtest. La scomposizione è in sequenza e con lo stesso motore del
  backtest: lordo = stesso backtest senza costi, commissioni = lordo − backtest con le sole commissioni,
  slippage = il resto fino al netto, così lordo − commissioni − slippage = netto (i numeri non sono
  arrotondati). Con stop o ordini rifiutati le parti dipendono dal percorso e una voce può risultare
  negativa, cioè a favore: la riga lo dice a parole («a favore: ha cambiato il percorso»), oltre al colore.
- **Confronto con il Buy & Hold** sotto rendimento, CAGR, Sharpe, volatilità e max
  drawdown, da `benchmark_metrics`: «sopra il Buy & Hold (13,96)» in verde, «sotto…» in rosso, «pari
  al Buy & Hold» in grigio, deciso sui numeri come sono mostrati. Per il drawdown il confronto è
  invertito («meno profondo del Buy & Hold» è verde), per la volatilità più bassa è meglio. Una
  nota ricorda che il confronto è sul periodo testato.
- **Altre statistiche** (richiudibili), sui trade netti di commissioni: expectancy, cioè il netto
  medio per trade (rossa e «negativa» se < 0) con intervallo al 95%, profit factor (verde e «buono»
  se ≥ 1,5; «nessuna perdita» quando l'API non può calcolarlo), accuracy per entità e per frequenza,
  fragility ratio, trade migliore e peggiore, vincite e perdite consecutive, esposizione, Calmar,
  durata del drawdown, ordini eseguiti (BUY e SELL) e, con gli stop attivi, le uscite per motivo
  (`exit_reasons`: «stop loss 4 · trailing stop 1»).
- **Rispetto al Buy & Hold** (`relative_metrics`, in «Altre statistiche»): beta, alfa annua
  (di Jensen), correlazione, tracking error e information ratio della strategia contro il Buy & Hold dello stesso
  capitale e periodo, con le note del server (poche barre, Buy & Hold fermo, strategia sempre in liquidità,
  stessi rendimenti) e il metodo; un valore non definito è «—» con «non definito (vedi note)». Come si calcolano:
  «Trade e metriche».
- **Profilo di rischio** (`risk_profile`): sotto le metriche principali una riga «Profilo di
  rischio: intermedio · Buy & Hold: aggressivo · recupero del drawdown peggiore: non recuperato» (la classe è
  scritta, il colore la accompagna soltanto) e in «Altre statistiche» la tabella strategia / Buy & Hold: classe,
  tempo sotto il massimo del drawdown peggiore (barre e giorni, oppure «non recuperato (sotto il massimo da N
  barre)»), tempo medio dei drawdown recuperati, recupero, recovery factor, max drawdown, volatilità e numero di
  drawdown. Sotto la tabella il testo delle soglie **come lo manda il server** (`rules`): «Soglie nostre, da
  tarare: prudente se max drawdown < 10% e volatilità annua < 15%; aggressivo se max drawdown > 25%; altrimenti
  intermedio. Recupero del drawdown peggiore: veloce sotto 20 barre, lento oltre 100 (barre del backtest: con
  candele intraday sono poche ore). Sotto 30 barre nessuna classe.»
- **Campione piccolo**: badge quando i trade chiusi sono meno di 30 (`sample_warning`).
- **Tabella dei trade** (`round_trips`): ingresso, uscita, barre, netto %, P&L, commissioni, stato,
  motivo dell'uscita (`exit_reason`: segnale, stop loss, take profit, trailing stop; «—» per il trade aperto);
  prima il più recente, il trade ancora aperto è segnato «aperto» e come uscita ha «— (ultimo
  close)»; oltre 10 righe c'è «Mostra tutti». Su schermi stretti scorrono le tabelle (trade e
  costi), non la pagina. Le intestazioni sono pulsanti che **ordinano la tabella**, anche da
  tastiera (Tab, poi Invio o spazio): la prima volta dal più recente, dal più alto o dalla A, la seconda al
  contrario; i valori mancanti (il P&L di un trade senza numero, l'uscita e il motivo del trade aperto) restano
  in fondo. L'intestazione ordinata ha `aria-sort` e una freccia disegnata dal CSS (il testo non cambia), il
  fuoco resta sul pulsante, una riga sotto dice l'ordine («Ordinati per P&L, dal più alto.») e l'ordine
  scelto resta per i backtest dopo; «Mostra tutti» taglia sulle prime 10 righe dell'ordine scelto.
- **Rendimenti mensili** (`monthly_returns` di `/api/backtest`, uguale nel sito senza
  server): sotto la tabella dei trade, un anno per riga con i dodici mesi e il composto dell'anno, e sotto
  la riga del Buy & Hold dello stesso mese. Ogni mese è l'equity all'ultima barra del mese contro quella
  del mese prima (il primo contro il capitale), quindi ∏(1 + m) − 1 è il rendimento totale; un mese senza
  barre è «·». Il mese è quello della data così come arriva (UTC per l'intraday). Sul telefono la colonna
  dell'anno resta ferma mentre la tabella scorre; un Buy & Hold più corto della curva lascia vuoti i primi mesi.
  Sopra la tabella un **grafico a barre** in SVG, senza librerie: per ogni mese la barra della
  strategia (blu) e quella del Buy & Hold (arancio), il primo e l'ultimo mese **tratteggiati** perché parziali, e
  due linee tratteggiate con la **media aritmetica dei mesi interi** («media mesi interi +0,31%», «B&H +0,62%»),
  da `monthly_summary` (che ha anche la media su tutti i mesi, i mesi positivi e il composto). Con pochi mesi
  (meno di 3) non c'è media e la nota lo dice; con molti mesi il grafico scorre dentro il suo riquadro (22 px a
  mese), non la pagina. La tabella resta: è l'alternativa testuale del grafico. Con un server di prima, senza
  `monthly_summary`, le barre ci sono senza medie e la nota dice «media non disponibile con questa API».
- **Motore a eventi**: con «A eventi» il backtest passa dal `PaperBroker` del bot
  (`backtest/event_driven.py`, `strict=False`), anche nel sito senza server (Pyodide). Una nota sotto
  le altre dice come compra («quantità fissa 3 a ogni acquisto» o «quota 40% della cassa») e quanti
  ordini il broker ha rifiutato o non sono partiti (`rejected_total`, `skipped_total`). Quel
  motore ha anche stop loss, take profit e trailing stop (`EVENTS_MODEL_STOPS` nella
  pagina): le uscite per motivo arrivano in «Altre statistiche» e nella tabella dei trade, compreso
  «stop delle protezioni» (`risk_stop_loss`) quando lo usa il backtest. Con la quantità fissa la riga
  «Risultati per…» non parla di quota investita. Gli ordini del backtest non finiscono nel registro del
  bot (`/api/logs`): il broker del backtest gira dentro `quiet_orders()`. Tempo misurato nel browser
  (Pyodide 314.0.8, BTC-USD 5m su 60 giorni, 17.231 barre): 1,3 s contro 0,4 s del vettorizzato; il
  limite di 20.000 barre di tutti i backtest basta, nessun limite in più.
- **Grafico dei prezzi**, sotto quello dell'equity, con
  [TradingView Lightweight Charts™](https://www.tradingview.com/lightweight-charts/) 5.3.0
  (Apache-2.0): candele del periodo valutato, SMA breve e lunga, un segno per ordine eseguito (▲ BUY
  verde sotto la candela, ▼ SELL rosso sopra; sotto i 600 px senza scritte) e, in un riquadro sotto, il
  **drawdown %** della strategia calcolato nella pagina dall'equity. Le barre arrivano dall'API
  (`bars`), tempi in secondi UTC; il grafico segue la larghezza della scheda. Un clic, un tocco o
  Invio su una riga della tabella dei trade porta il grafico su quel trade (con un margine; il trade
  aperto fino all'ultima candela). Il logo di TradingView sul grafico e la riga sotto con il link e
  «Copyright © TradingView, Inc.» sono la nota di attribuzione chiesta dalla licenza. Senza la
  libreria (CDN non raggiungibile o file rifiutato dal controllo d'integrità) o con un'API più vecchia
  senza `bars`, una riga dice perché manca. L'equity usa Chart.js. Con i livelli di uscita accesi, ogni trade ha anche il suo **stop**
  (rosa: quello attivo, il più alto tra fisso, trailing e canale) e il suo **take profit** (verde acqua),
  disegnati solo dall'entrata all'uscita (`trade_levels`). Con un gap in apertura la linea resta al livello,
  mentre il segno SELL mostra la barra dell'uscita. I livelli fuori dalla fascia di prezzi visibile non
  si vedono.
- **Dimensionamento** in «Opzioni avanzate»: «Quota della cassa» (come prima) o «Rischio fisso per
  trade (ATR)», che mostra rischio per trade (% della cassa, predefinito 1), stop teorico (× ATR, 2) e finestra dell'ATR
  (14), controllati nel browser con i limiti dell'API, e porta il motore a eventi; la richiesta di `/api/backtest` manda
  `sizer=volatility`, `risk_pct`, `atr_mult` e `atr_window` (costi e studi restano vettorizzati, senza). Col motore a
  eventi la pagina manda sempre il `sizer` (`fixed` con la quantità fissa, altrimenti `percent`), così l'API non usa
  quello del bot al posto del modulo. «Usa la configurazione del bot» porta nel modulo anche il rischio fisso del bot
  (`status.params.sizer`), le ipotesi lo dicono a parole («rischio 1% della cassa per trade, stop teorico a 2 × ATR(14)
  della candela del segnale, al massimo 100% della cassa»), «Rifai con gli stessi dati» e lo storico lo rimettono nel
  modulo. Con il filtro del consenso del bot acceso una riga dice che il backtest non lo simula.
- **Consenso tecnico**, riquadro accanto allo stato del bot: tre badge con il testo
  («15m · acquisto forte», non solo il colore) da `GET /api/rating`, e per timeframe una riga «12 compra · 5 vende ·
  4 neutri · saldo +0,333 · candela chiusa 2026-12-09 14:30 UTC» (saldo con 3 decimali, come la nota del filtro del bot).
  Si aggiorna ogni 5 minuti; un errore si dice nella riga annunciata (`role=status`) con «Riprova» e i badge di prima
  restano; il 503 «occupato» dell'API (già 2 richieste in corso) mostra il testo del server e si riprova da solo una
  volta dopo 5 secondi (anche per i pivot). Senza server 15m e 1h sono «solo con il server» e il giornaliero si calcola
  con Python nel browser quando c'è già (dopo un backtest) o con «Calcola il consenso giornaliero (carica Python)»,
  passando a `static_api.rating` l'ora dello snapshot (`data/index.json` → `updated_at`) come ora del download: senza,
  l'ultima candela giornaliera resta aperta. Lo stato del bot ha la riga «Filtro del consenso» (`status.rating_filter`:
  spento, oppure la regola con l'ultimo consenso e l'errore).
- **Pivot sul grafico dei prezzi**: dopo ogni backtest la pagina chiede `/api/rating?symbol=…&timeframes=1d` e
  disegna sulle candele 7 linee tratteggiate (R3…S3) dei pivot dell'ultima candela giornaliera chiusa; «Pivot sul
  grafico» sceglie nessuno, classici (predefinito) o Fibonacci senza scaricare di nuovo, la legenda dice la candela e
  H, L, C. Sotto i 600 px le linee non hanno titolo né etichetta sull'asse (l'ordine dall'alto è nella legenda).
- **Studi**: tre riquadri chiusi sotto i costi, calcolati solo quando si aprono e
  sui parametri dell'ultimo backtest (motore vettorizzato), **uno alla volta** (sul server ogni studio
  occupa la VM). Uno studio finito in errore ha «Riprova» e si ricalcola alla prossima apertura; con il
  503 (server occupato) riprova da solo una volta dopo 5 secondi. Gli orizzonti dello studio del segnale
  si controllano nel browser con i limiti dell'API e l'errore segna il campo. **Training e test**: candidati con il
  punteggio sul training e lo scelto, training contro test per i parametri scelti, avvisi «non
  utilizzabile» (`usable`) e «degradato» (`degraded`, con il motivo) e la nota «Non riscegliere dopo
  aver visto il test». Sopra il riquadro si sceglie il metodo: «Griglia delle coppie» (la
  richiesta di sempre, senza `method` né `seed`) o «Ricerca genetica (seme fisso)», che manda `method=genetic` e il
  seme (intero tra 0 e 4294967295, 12345 all'apertura; con la griglia il campo è spento e cambiarlo non rifà lo
  studio; una scelta uguale a quella già calcolata non manda una seconda richiesta; se dopo il seme si passa al menu
  del metodo decide il menu, con una richiesta sola). Nel sito senza server la pagina
  resta ferma qualche secondo durante la ricerca genetica, e la nota sotto il menu lo dice. Il seme si controlla nel
  browser e un valore sbagliato segna il campo senza mandare la richiesta; un 422 del server sul seme segna lo
  stesso campo. Con la ricerca genetica il riquadro dice «Ricerca genetica solo sul training: 16 individui × 10
  generazioni, seme 7, 91 combinazioni valutate, SMA brevi 5–50, lunghe 50–200» (gli intervalli veri della ricerca,
  da `genetic.space`) e la tabella diventa «Migliori
  combinazioni valutate (prime 20)», con la scelta in testa; se il server non ha la ricerca genetica (risposta
  senza `method`) la pagina dice «Questo server non ha la ricerca genetica: risultato con la griglia». Se la ricerca
  non trova nessuna combinazione valida il 422 diventa «…prova un altro «Seme» (le SMA provate sono quelle
  predefinite)» e segna il campo del seme.
  **Monte Carlo sui trade**: percentili 5–95 di rendimento finale e drawdown
  contro il reale, scenari «rimescolati» o «bootstrap», e la banda p5–p95 sul grafico dell'equity agli
  istanti d'uscita dei trade chiusi (con `next_open` la barra dell'uscita, con `close` quella dopo), solo
  se il backtest sopra è vettorizzato: col motore a eventi la curva è un'altra e il riquadro lo dice.
  **Studio del segnale**: per orizzonte eventi, positivi, media, mediana, peggiore contro la baseline di
  tutte le barre, **senza costi**; con molti eventi «550 passaggi del segnale da 0 a 1, mostrati gli
  ultimi 500» (`events_total`, `events_truncated`). Sotto la tabella, per ogni orizzonte, una tabella 2×2
  (`confusion`, `research.signal_confusion`): il segnale di ogni barra letto come previsione «sale» (1) o
  «non sale» (0) contro il close a h barre, che deve superare il costo di andata e ritorno (soglia =
  2 × `fee_bps`, strettamente maggiore); le ultime h barre restano fuori. Presi, falsi allarmi, mancati,
  fuori giusto, precisione, richiamo e quota di salite. Come per il backtest, una
  risposta superata (nuovo backtest, nuovo calcolo) si scarta. Gli endpoint e `web/studies.py` sono del
  branch degli studi: senza quel modulo il sito senza server lo dice nel riquadro.
- **Calcoli in background**: con il server, se `GET /api/jobs/stats` dice che i lavori
  sono accesi (letto una volta per server), ogni studio parte come lavoro: `POST /api/jobs?kind=<studio>&<parametri della
  GET>` (mai `engine`, `trade_quantity` né `costs_breakdown`, che valgono solo per `kind=backtest`), poi la pagina chiede lo
  stato ogni `poll_after_seconds` (ogni 2 s dopo i primi 10). Il riquadro dice la fase («In coda: 1 calcolo prima del tuo…»,
  «In attesa che finisca un altro studio…», «Caricamento dei dati… (2/6 simboli)», «Calcolo in corso da 12 s (massimo
  120 s)…»): gli screen reader sentono solo il cambio di fase, i secondi e i simboli cambiano in silenzio. «Annulla»
  (a tutta larghezza sul telefono) ferma davvero il calcolo sul server; se la cancel arriva mentre i dati si caricano la
  pagina continua a chiedere lo stato finché non è finale, poi «Calcolo annullato.» con «Riprova», che prende il fuoco.
  Un nuovo backtest, o un nuovo calcolo dello stesso studio, annulla da solo il lavoro superato. Il risultato è lo stesso
  JSON della GET e si disegna allo stesso modo; gli errori hanno codice e testo della GET (422 senza «Riprova»; tempo
  scaduto 504, abbandono 410 e gli altri con «Riprova»). Coda piena (503): un nuovo tentativo dopo 5 s, come per la GET.
  Lavoro che il server non ha più (riavvio, oppure risultato già tolto: resta 10 minuti e solo fra gli ultimi 5 lavori
  finiti): «Il server non ha più questo calcolo: …» con «Riprova». Con `JOBS_REQUIRE_API_KEY=true` e `CONTROL_API_KEY`
  vuota la POST dà 503 (`KEY_MISSING_DETAIL`, senza `Retry-After`): la pagina torna subito alle GET su quel server. Il
  lavoro resta sul server su cui è nato, anche se intanto la pagina passa a quello di riserva. La POST non ha header propri
  (niente preflight CORS da GitHub Pages) tranne `X-API-Key` se la casella è compilata. Si torna alle GET di prima con un
  server senza lavori (404 o 405: server di prima o `JOBS_ENABLED=false`), con una POST che chiede la chiave (401, 403:
  `JOBS_REQUIRE_API_KEY=true`; il rifiuto si ricorda per server e chiave, e una chiave nuova nella casella si riprova) o
  che non arriva al server; nel sito senza server i lavori non si chiedono mai. «Calcolo annullato.» e gli errori degli
  studi si annunciano anche da una regione fuori schermo che resta nella pagina. Il backtest principale resta una GET
  (è veloce).
- **Dati ripetibili**: nelle «Ipotesi del backtest», accanto all'impronta, «Rifai con gli
  stessi dati» rimette nel modulo i parametri della prova mostrata e la rifà con `dataset=<impronta>`: stessi dati anche se
  intanto ne sono arrivati di nuovi (sul server dall'archivio dei dati, senza scaricarli; nel sito senza server finché lo
  snapshot è quello). Nello storico ogni prova ha «Rifai», che fa lo stesso con l'impronta salvata (una voce senza
  impronta si rifà con i dati di oggi). L'impronta vale per quel backtest, per i suoi costi e per gli studi che lo seguono
  (non per «Più simboli», dove l'API la rifiuta); il backtest dopo non la porta più. La riga «Risultati per…» aggiunge
  «Stessi dati della prova scelta (impronta 1a2b3c4d).» e la prova rifatta sostituisce la sua voce nello storico (stessa
  chiave). Se quei dati non ci sono più compare il testo del 404 del server così com'è («Dati con impronta … non
  disponibili per SPY 1d 2y: …») con «Rifai con i dati di oggi», che rifà lo stesso backtest senza impronta. Dopo
  «Rifai» il fuoco va su «Esegui backtest»; dopo il 404 di un «Rifai» va su «Rifai con i dati di oggi». Nel sito senza
  server `DatasetUnavailableError` di Python diventa lo stesso 404, con lo stesso testo e senza il nome della classe.
- **Griglia delle SMA** (riquadro tra gli studi, `/api/backtest/grid` o `web/studies.py`
  nel browser): SMA brevi e lunghe (virgole; controllate nel browser con i limiti dell'API: al massimo 400
  coppie breve < lunga; con quota diversa da 100 o uno stop ogni cella è un backtest e il limite è 40, con lo
  stesso messaggio dell'API) e criterio (Sharpe, rendimento, CAGR o max drawdown). Una **mappa di calore**: una
  riga per breve, una colonna per lunga, il valore scritto in ogni cella e il colore da rosso (peggiore) a
  verde (migliore); la migliore ha ★, le celle senza dati «—», le coppie non valide «·». Sotto, il Buy & Hold
  dello stesso periodo e l'avviso «in campione»: la scelta va verificata in «Training e test». Con
  `max_drawdown` la cella migliore è quella con il **drawdown meno profondo**, che tende a premiare le celle
  con pochi trade (meno tempo investito): non è la più redditizia.
- **Più simboli** (`/api/backtest/multi` o `studies.multi` nel browser): da 1 a 6 simboli,
  una riga per simbolo con fonte dei dati, rendimento, Buy & Hold dello stesso simbolo, scarto, Sharpe, max
  DD, ordini e win rate, e la riga «media» (media semplice, non un portafoglio). Un simbolo che fallisce ha
  la sua riga d'errore e non ferma gli altri. Una riga su dati simulati (`data_warning`) ha il badge «dati
  simulati», la nota dice quante sono (`mock_count`) e la media le lascia fuori quando ci sono dati veri
  («media (2; 1 simulati esclusi)», `mock_excluded`). Nel sito senza server ogni simbolo passa da
  `static_api.snapshot_name` prima di cercare `data/<SIMBOLO>.csv` (un simbolo con caratteri non ammessi non
  diventa un percorso e usa la serie mock); `data_as_of` per riga lo aggiunge la pagina.
- **Qualità delle candele e riscaldamento**: nelle «Ipotesi del backtest» la riga
  «Qualità delle candele» (`assumptions.candle_quality`, `utils/candle_checks.py`: errori per prezzi ≤ 0 o
  high < low, avvisi per buchi e volume a zero, «nessun problema su 504 candele» altrimenti) e la riga
  «Riscaldamento degli indicatori» (`warmup`, da quando ogni indicatore è definito; uguale nei due motori). Nel
  sito senza server `utils/candle_checks.py` è in `OPTIONAL_PY_FILES`: senza, la riga non c'è. Nello «Stato del
  bot» la riga «Qualità candele» compare quando il bot scrive `data.quality`. Le due
  righe dicono anche con che calendario si contano i buchi («calendario NYSE/Nasdaq, festività fino al 2027», «calendario
  Crypto 24/7», oppure «regola generica» per le borse senza tabella), e nello stato del bot, con `DATA_QUALITY_BLOCK=true`,
  perché i nuovi BUY sono sospesi («nuovi BUY sospesi: buchi nelle candele dell'ultima ora (2, ultimo da 2026-12-09 09:20
  a 2026-12-09 09:40 UTC)», oppure «candele con errori»); la riga «Nuovi BUY sospesi da» dice da quando (`blocked_since`,
  ISO con `+00:00`, mostrato come «2026-12-09 08:15 UTC»; gli orari delle candele arrivano senza fuso e sono UTC).
  Una risposta senza queste chiavi (server di prima) dà le righe di prima. La riga «Staffetta» dice anche
  fra quanto parte il bot (`take_in_seconds`), lo stop a mano (`manual_stop`) e gli ordini non partiti perché
  la VM rispondeva (`gate_skips`, con l'ora dell'ultima sonda del cancello, `last_gate_at`).
- **Andamento del bot** (riquadro chiuso sopra il backtest): aperto, legge
  `/api/bot/equity?limit=1000` (nel sito senza server `state/equity.csv`) e mostra cicli, periodo, rendimento
  del bot contro il **Buy & Hold dal prezzo della prima riga** (senza costi), dal capitale iniziale se l'API
  lo dà, e un grafico SVG con le due linee. Sul server di riserva la nota dice «conto di riserva»; se ci sono
  righe sulla serie simulata (`data_source` mock) la nota non dice «su dati veri» e un avviso rosso le conta. Si aggiorna con la pagina solo finché è aperto; un errore lascia i
  dati di prima con l'avviso.
  Sulla linea del bot un **segno** mostra ogni ordine (▲ BUY, ▼ SELL, la data nel tooltip): l'`action` della riga
  del ciclo oppure, per un ordine eseguito tra due cicli (per esempio «Close everything and stop»), posizione e
  cassa cambiate rispetto alla riga prima, segnate sul primo ciclo successivo. Una vendita fatta poco prima di una
  riga di acquisto ha il suo ▼ quando le righe la mostrano (la posizione non è salita, o la cassa non è scesa); prima
  di un acquisto più grande sembra un'aggiunta e non è segnata. Un azzeramento del conto simulato (cassa tornata al capitale iniziale, nessuna
  posizione) non è segnato; se la pagina non ha quel capitale, o nel frattempo è cambiato, l'azzeramento appare come
  un SELL. Gli ordini più vecchi della prima riga mostrata non hanno un punto.
  Sotto l'andamento, **Mesi del bot** (`GET /api/bot/equity/monthly`): grafico a
  barre bot / Buy & Hold e tabella (mese, bot %, B&H %, cicli, «parziale», «parziale: dopo una pausa», «dati
  simulati (N cicli)»), mesi interi su dati veri, media dei mesi interi e composto. Il rendimento di un mese è
  l'equity all'ultimo ciclo del mese contro l'ultimo ciclo del mese prima con cicli (il primo mese contro il primo
  ciclo registrato, non il capitale iniziale), il Buy & Hold dal prezzo senza costi, i mesi in UTC. Limiti, detti
  nella nota: il primo mese, quello in corso e quelli dopo una pausa (bot spento) sono parziali; i mesi con cicli
  su dati simulati sono bordati di rosso; entrambi restano **fuori dalle medie**, e se un mese intero non ha
  rendimento (equity a 0 il mese prima) la media lo dice («media su 2 mesi: gli altri mesi interi non hanno un
  rendimento»). Con la memoria del server (senza archivio) i mesi sono solo quelli degli ultimi 2000 cicli e si
  azzerano al riavvio; sul server di riserva sono quelli del conto di Render, non della VM; un conto azzerato o
  un cambio di `INITIAL_CAPITAL` sullo stesso server sembra un rendimento (non si riconosce). Nel sito senza server
  gli stessi mesi si calcolano nella pagina (`botMonthly`, la stessa regola di `core/bot_months.py`) da **tutte**
  le righe di `state/equity.csv`, non solo dalle ultime 1000 dell'andamento. Un server di prima risponde 404 e la
  pagina scrive «Mesi non disponibili: il server non ha ancora /api/bot/equity/monthly.».
- **Idoneità della strategia** (scheda sopra «Andamento del bot»; `fitness` in `/api/status`; regola da un corso, non
  dimostrata, **solo informativa**: il bot non si mette mai in pausa). Sugli ultimi 60 giorni registrati e sugli ultimi
  30 di questi la strategia è «idonea» se entrambe le somme dei rendimenti giornalieri sono > 0 e la media mensile sui
  30 giorni è più alta di quella sui 60 (se è uguale è «non idonea»); con meno di 60 giorni dice «dati insufficienti». Un
  giorno è una data UTC. Prima contano i giorni del conto paper: solo quelli completi (oggi escluso) senza cicli
  simulati; un giorno parte dall'ultima equity del giorno registrato prima, i buchi non si riempiono. Quelli che mancano
  vengono da un backtest di 60 giorni della configurazione del bot (stesse candele, quota, dimensionamento e costi),
  solo per date prima del primo giorno paper; i 60 giorni di Yahoo comprendono oggi, quindi nel giorno in cui il bot parte
  la giornata in corso del backtest completa i 60 (il giorno dopo la sostituisce il giorno paper); con più di 30 giorni di backtest la scheda dice «(mostly from backtest)».
  Il server la calcola solo mentre il bot è acceso (controllo ogni minuto, backtest scaricato una volta; dopo un errore o
  con dati simulati riprova dopo un'ora); `/api/status` non calcola e non scarica mai. Nel sito senza server la calcola
  la pagina da `state/equity.csv` quando Python è caricato, con i soli giorni paper.
- **Risultati del bot** (riquadro chiuso dopo «Andamento del bot»; operazioni del conto paper, profitto e rendimenti
  giornalieri): `GET /api/trades?limit=50&offset=0` (1–500, dalle più recenti; un'operazione va da quantità 0 di nuovo a
  0, più ordini si mediano per quantità, una aperta è valutata all'ultimo prezzo senza commissione di uscita),
  `GET /api/profit` (equity, P&L, commissioni, rendimento totale, Buy & Hold dal primo prezzo registrato, win rate,
  expectancy, profit factor, `mock_cycles`) e `GET /api/daily?days=30` (1–365: rendimento, Buy & Hold, P&L, equity
  finale, operazioni chiuse per giorno UTC; `simulated`, `reset`, `complete`). Con l'archivio acceso leggono quello,
  altrimenti la memoria del server (si azzera al riavvio, detto in `notes`). Il riquadro mette il bot accanto
  all'ultimo backtest (i periodi possono essere diversi) e mostra un avviso rosso se ci sono cicli simulati. Nel sito
  senza server gli stessi numeri vengono da `state/status.json` e `state/equity.csv`; `status.json` pubblica solo gli
  ultimi 50 ordini, quindi commissioni e statistiche sulle operazioni coprono solo quelli (detto nella nota).
- **Studio dell'idoneità** (riquadro «Strategy fitness rule» sotto il backtest; `GET /api/backtest/fitness-study`,
  stessi parametri di `/api/backtest`): la regola applicata giorno per giorno al backtest, ogni giorno solo con i giorni
  precedenti. Un giorno «non idoneo» è in pausa (rendimento 0), con «dati insufficienti» la strategia opera normalmente;
  una pausa o una ripresa mentre si è in posizione costa commissione più slippage sulla quota investita. Confronta con
  la regola, senza e Buy & Hold (equity finale, rendimento, max drawdown, sulle chiusure giornaliere) e richiede almeno
  61 giorni valutati.
- **Limiti delle funzioni qui sopra**: (1) servono 60 giorni e il backtest ne copre 60 (oggi compreso), quindi non c'è
  margine: un riscaldamento più lungo, le azioni (solo giorni di borsa) o giorni
  mancanti tra quelli paper possono lasciare «dati insufficienti» molto più a lungo, finché i giorni paper non riempiono
  la finestra; con l'archivio spento ogni riavvio cancella i giorni paper; (2) con candele giornaliere (il riscaldamento
  lascia circa 10 giorni) e da 1m (7 giorni di storico) resta «dati insufficienti» finché i giorni paper non riempiono
  la finestra; (3) per le azioni il bot acceso 24/7 registra i giorni del fine settimana a circa 0%, il backtest ha solo
  i giorni di borsa; (4) un azzeramento del conto con un capitale iniziale diverso non si riconosce; non si riconosce
  nemmeno un azzeramento seguito da un BUY nello stesso ciclo, che mostra un falso risultato giornaliero (una perdita,
  se il conto era sopra il capitale iniziale); (5) la prima lettura di un anno di archivio (circa 525 000 righe) richiede
  qualche secondo in un thread di lavoro: intanto `/api/profit` e `/api/daily` rispondono dalla memoria del server e lo
  dicono; (6) le protezioni `RISK_*` e il filtro di consenso non sono simulati nel backtest dell'idoneità; (7) lo studio
  dell'idoneità giudica circa un solo giorno con 60 giorni di candele da 5m o 15m e rifiuta 30m e 1m (servono almeno 61
  giorni valutati): è utile da 1h su 2y o con candele giornaliere; (8) il Buy & Hold di «Bot results» usa i giorni senza
  cicli simulati (tutti, se l'intero storico è simulato), e quando il primo ordine è più vecchio del primo giorno
  conservato (400 giorni in memoria, 365 nell'archivio) copre un periodo più corto del rendimento totale, detto nella
  nota.
- **Librerie dal CDN**: Chart.js 4.4.1 e Lightweight Charts 5.3.0 da jsDelivr (`/npm/`, i
  file dei pacchetti npm così come sono), con versione esatta, `integrity` sha384 e
  `crossorigin="anonymous"`: un file diverso non viene eseguito, e la pagina lo dice («Grafico
  dell'equity non disponibile: la libreria Chart.js non si è caricata…», lo stesso per i prezzi). Gli
  script hanno `defer` e la pagina li aspetta prima di disegnare. Come ricalcolare gli hash:
  `.claude/references/cdn-libraries.md`. Il controllo copre questi due script, non Pyodide.
- **Costi e log richiudibili**: sotto i 600 px di larghezza «Sensibilità ai costi» e
  «Log» partono chiusi, su schermi larghi aperti; l'ultima apertura o chiusura fatta a mano vale per
  la scheda del browser (`sessionStorage`). «Riprova» sui log li apre.

I numeri sono scritti all'italiana, con il punto delle migliaia e la virgola dei decimali
(`9.589,57`, `+5,38`, `-14,48`); un valore mancante è «—». Colore, segno e parole seguono il numero
come è mostrato: un'expectancy di −0,004 si legge `0,00` e non è né rossa né «negativa».

## Fase 1 — Struttura della directory

```
QuantTradingSystem/
├── main.py                  # Entry point: server FastAPI, endpoint API e dashboard
├── config.py                # Configurazione da variabili d'ambiente
├── core/
│   ├── __init__.py
│   ├── engine.py            # Loop del bot: dati -> strategia -> broker
│   ├── pipeline.py          # Passi del ciclo: Target, RiskManager, Sizer, Executor
│   ├── bot_months.py        # Mesi del conto paper del bot (funzioni pure, GET /api/bot/equity/monthly)
│   ├── standby.py           # Staffetta del bot fra la VM Oracle e la riserva su Render
│   └── state_store.py       # Archivio SQLite facoltativo del bot (STATE_DB_PATH)
├── strategy/
│   ├── __init__.py
│   ├── quant_model.py       # registro delle strategie, Moving Average Crossover, backtest e metriche
│   ├── rsi_macd.py          # RSI + MACD + stocastico con regole fuzzy (long-only)
│   ├── volatility_breakout.py # Breakout dopo una contrazione di volatilità (long-only)
│   ├── indicators.py        # RSI, MACD, stocastico, ATR, ADX, Bollinger, Donchian, %R, CCI, OBV, MFI, PSAR, Ichimoku, ATR trailing stop
│   ├── optimization.py      # Ricerca dei parametri: griglia o algoritmo genetico
│   ├── metrics.py           # Barre/anno per mercato e intervallo, statistiche per trade
│   ├── rating.py            # Consenso tecnico (21 votanti) e pivot classici e di Fibonacci
│   ├── research.py          # Costi × slippage, walk-forward, holdout, Monte Carlo, studio dei segnali
│   └── lookahead.py         # Controllo automatico del look-ahead per troncamento dei dati
├── utils/
│   ├── __init__.py
│   ├── data_fetcher.py      # Dati OHLCV: Yahoo Finance + fallback mock (GBM), provenienza
│   ├── data_health.py       # Controllo della fonte dati con simboli canarino
│   ├── candle_checks.py     # Qualità delle candele OHLCV (prezzi, volumi, buchi)
│   ├── market_calendar.py   # Calendari delle borse per il controllo dei buchi
│   ├── dataset_store.py     # Archivio dei dati delle ultime prove (dataset=<impronta>)
│   └── logger.py            # Logging su stdout + buffer in memoria per /api/logs
├── backtest/
│   ├── __init__.py
│   └── event_driven.py      # Backtest a eventi con il PaperBroker, parità con il vettorizzato
├── execution/
│   ├── __init__.py
│   ├── broker.py            # PaperBroker + placeholder Alpaca / ccxt, stati dell'ordine
│   └── reconcile.py         # Ricalcolo indipendente del registro del PaperBroker
├── templates/
│   └── dashboard.html       # Dashboard web (stato, controlli, backtest, log); anche statica
├── web/
│   ├── __init__.py
│   ├── report.py            # Ipotesi del backtest, impronta dei dati, metriche del Buy & Hold
│   ├── rating.py            # /api/rating: parametri e risposta, uguali per API e sito senza server
│   ├── static_api.py        # /api/backtest e /api/backtest/costs per Pyodide (sito senza server)
│   ├── studies.py           # Studi fuori campione, griglia e confronto fra simboli (API e sito senza server)
│   ├── jobs.py              # Calcoli in background con stato e annullamento (/api/jobs), solo server
│   └── job_worker.py        # Processo figlio dei calcoli in background, solo server
├── tools/                   # bot_once (un ciclo, stato su file), data_snapshot, build_static_site, config_pages,
│                            # compare_external (+ external_runners/), bench_grid, app_report e analyze_apps.sh,
│                            # prove nel browser (smoke_dashboard.sh, smoke_static.sh)
├── tests/                   # pytest: conftest.py (dati mock, nessuna rete), job_helpers.py, fixtures/
│                            # e 66 file test_*.py (API, strategie, backtest, bot, broker, dashboard, deploy)
├── docs/
│   └── analyzed-apps/      # Schede delle app di riferimento (REA)
├── requirements.txt         # Dipendenze di runtime
├── requirements-dev.txt     # Dipendenze di test (pytest, httpx)
├── requirements-compare.txt # Dipendenze del confronto con Backtesting.py e Backtrader (ambiente separato)
├── constraints-compare.txt  # Versioni fissate per quel confronto
├── pytest.ini               # Marcatore `external` (confronti con librerie esterne)
├── Dockerfile               # Immagine di API + bot
├── .dockerignore
├── render.yaml              # Blueprint Render (riserva gratuita)
├── deploy/                  # compose, Caddy e guida della VM Oracle (deploy/README.md)
├── .github/workflows/       # test, pages (GitHub Pages e bot), deploy-backend, sentinella, sentinel-guard,
│                            # render-relay, render-keys
├── .claude/                 # Agenti, skill, hook e server MCP (REA) per Claude Code
├── AGENTS.md                # Istruzioni per gli agenti di programmazione
├── CLAUDE.md                # Istruzioni specifiche per Claude Code
├── .mcp.json                # Server MCP del progetto (REA)
├── .env.example             # Template variabili d'ambiente
├── .gitignore
├── README.md                # versione inglese
└── README.it.md             # questo file (italiano)
```

## Fase 2 — Componenti principali

| File | Ruolo |
|---|---|
| `main.py` | App FastAPI: dashboard `/` e `/config.js`, `/health`, `/api/status`, `/api/bot/{start,stop,run-once,equity}`, `/api/bot/equity/monthly`, `/api/trades`, `/api/profit`, `/api/daily`, `/api/signals`, `/api/strategies`, `/api/backtest` e le sue varianti (`/costs`, `/holdout`, `/monte-carlo`, `/signal-study`, `/grid`, `/multi`, `/fitness-study`), `/api/jobs`, `/api/jobs/stats`, `/api/jobs/{job_id}`, `/api/rating`, `/api/data-health`, `/api/logs`, Swagger su `/docs` |
| `strategy/quant_model.py` | `MovingAverageCrossover` (SMA breve vs SMA lunga), backtest senza look-ahead bias, costi in bps, metriche (CAGR, Sharpe, Sortino, Max Drawdown, win rate) |
| `strategy/metrics.py` | Barre per anno per mercato (crypto 24/7, azioni, forex) e intervallo, oppure misurate dalle date; profit factor e altre statistiche per trade |
| `strategy/rsi_macd.py` | `RsiMacdFuzzy`: seconda strategia, stessa interfaccia di `MovingAverageCrossover`. Regole fuzzy su RSI, istogramma MACD (z-score mobile) e stocastico, dalla tesi THESIS-fuzzylogic-stocks (codice riscritto) |
| `strategy/volatility_breakout.py` | `VolatilityBreakout`: terza strategia. Bande di Bollinger strette (`squeeze_mode` `absolute`) o calo della deviazione dei close (`relative`), poi un close sopra il canale di Donchian; uscita sotto la banda centrale |
| `strategy/optimization.py` | `grid_search` e `genetic_search` (torneo, incrocio uniforme, mutazione, elitismo; obiettivo Sharpe, rendimento o 0,7·guadagno + 0,3·Sharpe come nella tesi). Ogni riga ha `round_trips` e `sample_warning`; `min_round_trips` esclude le combinazioni con pochi trade chiusi; `select="eb"` sceglie per rendimento medio per trade corretto con Empirical Bayes. Risultati in campione: per la scelta vera usare `walk_forward` |
| `strategy/research.py` | `cost_sensitivity` (commissioni ×1/×2/×3 e slippage 0/5 bps, `/api/backtest/costs` e tabella in dashboard), `walk_forward` (parametri scelti solo sul training, test fuori campione, periodo finale riservato), `holdout_validation` (un taglio training/test), `monte_carlo` (trade rimescolati o ricampionati) e `signal_study` (rendimento a 1, 5 e 20 barre dopo ogni ingresso) |
| `tools/compare_external.py` | Confronto con Vibe-Trading sugli stessi dati, commissioni e prezzi di esecuzione |
| `utils/data_fetcher.py` | `MarketDataFetcher` con cache TTL; Yahoo Finance via `yfinance`, fallback su serie GBM deterministica, sempre dichiarato (`DataInfo`) |
| `utils/data_health.py` | `python -m utils.data_health`: prova BTC-USD e SPY su Yahoo senza ripiego, esce con 1 se una fonte non risponde o è vecchia |
| `core/engine.py` | `TradingEngine`: ciclo periodico asincrono che allinea la posizione al segnale |
| `core/bot_months.py` | Mesi del conto paper del bot: funzioni pure (`bot_monthly`, `month_digests`, `monthly_from_digests`) usate da `TradingEngine.equity_months` per `GET /api/bot/equity/monthly`; la pagina ha la stessa regola in JavaScript (`botMonthly`), provata sulla fixture condivisa `tests/fixtures/bot_months.json`. Non è nel sito senza server |
| `strategy/fitness.py` | Regola di idoneità della strategia, riassunti per giorno e studio (solo informativa, funzioni pure) |
| `execution/trades.py` | Operazioni e loro statistiche ricostruite dagli ordini eseguiti del broker paper |
| `core/bot_results.py`, `web/bot_results.py` | Riassunti per giorno, `/api/trades`, `/api/profit`, `/api/daily` e `status.fitness` |
| `core/standby.py` | Staffetta del bot su Render: controlla ogni minuto il `/health` della VM (`STANDBY_PRIMARY_URL`), avvia il bot quando la VM non risponde da 3 minuti e lo ferma quando risponde di nuovo da 2 (vedi «2c. Riserva su Render») |
| `core/state_store.py` | Archivio SQLite facoltativo (`STATE_DB_PATH`): conto, ordini, equity e segnali, una transazione per ciclo, così un riavvio non azzera il paper broker |
| `strategy/lookahead.py` | `check_lookahead`: controllo automatico del look-ahead per troncamento dei dati (il valore di una colonna alla barra t non deve cambiare togliendo le barre successive) |
| `utils/candle_checks.py` e `utils/market_calendar.py` | Qualità delle candele OHLCV (prezzi, volumi, buchi) con i calendari delle borse; funzioni pure, uguali nel bot e nel sito senza server |
| `utils/dataset_store.py` | Archivio dei dati delle ultime prove: con `dataset=<impronta>` un backtest o uno studio si rifà sugli stessi dati senza scaricarli di nuovo (solo server) |
| `web/studies.py` | Studi fuori campione, griglia SMA e stesso backtest su più simboli, per l'API e per il sito senza server |
| `web/jobs.py` e `web/job_worker.py` | Calcoli in background con stato e annullamento (`/api/jobs`): il calcolo gira in un processo figlio, uno alla volta, con una coda corta (solo server) |
| `execution/broker.py` | `PaperBroker` in memoria; `AlpacaBroker` e `CcxtBroker` pronti da completare. Stati dell'ordine (`new`, `open`, `partially_filled`, `filled`, `canceled`, `rejected`, `pending_cancel`); un ordine senza liquidità è `rejected`, fuori dal registro: resta tra gli ultimi rifiutati (`rejected_orders`) |
| `execution/reconcile.py` | `reconcile_broker(broker)`: rifà cassa, posizioni, costo medio e NAV in `Decimal` dagli ordini e segnala ogni campo del conto che non torna |

**Struttura del ciclo del bot.** `TradingEngine.run_cycle` (`core/engine.py`) resta l'unico punto
d'ingresso e mette in fila passi separati, come l'Algorithm Framework di QuantConnect LEAN, definiti
in `core/pipeline.py`, un modulo puro senza configurazione, rete né orologio: dati → segnale della
strategia → `Target` (peso 0 = fuori, 1 = dentro) → `RiskManager` (oggi `DataGuard`: niente ordini
con dati di ripiego o vecchi; lo stesso controllo dà `data.orders_blocked` in `/api/status`) →
`Sizer` (`PercentOfCashSizer` con `POSITION_SIZE_PCT`, oppure `FixedQuantitySizer` se
`TRADE_QUANTITY` > 0, oppure `VolatilitySizer` con `SIZER=volatility`, vedi «Dimensionamento per
volatilità»; un `TRADE_QUANTITY` o un `POSITION_SIZE_PCT` non finito (NaN, ±inf) ferma
l'avvio con un errore di `Settings`, mentre zero o un valore negativo di `TRADE_QUANTITY` valgono
come «non usata» e resta `POSITION_SIZE_PCT`) → `Executor`, che invia l'ordine con `broker.place_order` e non ripete
a ogni ciclo un acquisto già rifiutato: si riprova solo se prezzo o costi scendono, o cambiano lato, quantità o cassa. Un'ultima chiusura non finita o
≤ 0 è un errore del ciclo: nessun ordine e conto non toccato. Ogni ordine ha uno stato (`new`,
`open`, `partially_filled`, `pending_cancel`, `filled`, `canceled`, `rejected`) con passaggi ammessi
e controllati (`Order.transition`). Un rifiuto è un ordine `rejected` con il motivo, non
un'eccezione: il PaperBroker non tocca cassa né posizioni, lo conta in `rejected_count` e lo tiene
tra gli ultimi rifiutati, tranne gli ordini con quantità o prezzo non validi (zero, negativi, NaN,
infiniti), che sono contati e scritti nei log ma non salvati, perché lo stato su disco accetta solo
numeri finiti maggiori di zero. Su disco arrivano solo ordini `filled` (nel registro) e `rejected`
(tra i rifiutati), nel formato di sempre (`version: 1`), e il bot su GitHub Actions sovrascrive
`broker.json` solo se lo stato nuovo si ricarica. `submit_order` resta per chi preferisce
l'eccezione `OrderRejected`. Dimensionatore e controllo del rischio si possono sostituire passando
`sizer=` e `risk=` a `TradingEngine`. Le stesse classi servono al backtest a eventi
(`backtest/event_driven.py`, vedi «Backtest a eventi»; `place_order` accetta un `timestamp` per
l'orologio simulato); il backtest della dashboard resta quello vettorizzato di `strategy/quant_model.py`.

Lo stato salvato resta compatibile in entrambe le direzioni con il codice di 8ce7446 (prima degli
stati dell'ordine): `broker.json` e `status.json` scritti da questo codice, anche con un
ordine rifiutato, si caricano con quel codice e viceversa (provato con `tools/bot_once.py` su dati
mock, cicli alternati tra i due codici sulla stessa cartella di stato).

### La strategia in breve

```
SMA_short > SMA_long  ->  signal = 1 (long)
SMA_short <= SMA_long ->  signal = 0 (flat)
h(t) = signal(t-1)                         # posizione detenuta: niente look-ahead
P(t) = open(t) · (1 ± slippage_bps/10000)  # prezzo eseguito (execution = "next_open"): + acquisto, − vendita
r(t) = (1 + h(t-1)·(P(t)/close(t-1) − 1)) · (1 + h(t)·(close(t)/P(t) − 1)) · (1 − c·|h(t) − h(t-1)|) − 1
       con c = fee_bps / 10000
```

L'ordine nato dal segnale della barra t-1 si esegue all'**open della barra t**: sulla barra
d'ingresso la strategia guadagna open→close, su quella d'uscita close precedente→open, e il
salto tra il close del segnale e l'open successivo non è suo. La commissione cade sulla barra
d'esecuzione. I trade hanno la data della barra d'esecuzione e il suo open come prezzo. Un
segnale che cambia sull'ultima barra non si esegue: compare in `pending_order`. Se l'open di
una barra manca si usa il close precedente (`open_missing_bars` le conta); senza colonna
`open` il backtest chiede `execution="close"`.

`slippage_bps` (predefinito 0, consigliato 5; in `StrategyParams`, `/api/backtest` e sito senza
server) sposta il prezzo eseguito a sfavore: si compra a open × (1 + s) e si vende a
open × (1 − s), e i trade riportano quel prezzo. La tabella dei costi (`cost_sensitivity`) usa
lo stesso meccanismo: lo slippage di ogni scenario si somma a quello di base sul prezzo, non
alla commissione.

`position_size_pct` (predefinito 100; in `StrategyParams`, `RsiMacdParams`, `VolatilityBreakoutParams`,
`/api/backtest` e sito senza server) è la quota della cassa investita a ogni BUY, come `POSITION_SIZE_PCT` del bot
(`core.engine._buy_quantity`). Il resto resta in liquidità e la posizione **non si ribilancia**
fino alla vendita: con w = quota / 100 e G(t) = crescita dall'ingresso del trade, il capitale
vale `(1 − w) + w · G(t)` volte quello di prima dell'ingresso (`quant_model.scale_exposure`),
non «w × rendimento di ogni barra». Nella tabella dei trade `quantity`, `pnl` e `fees` sono
sulla quota investita; `net_pct`, MAE/MFE, win rate, expectancy ed `exposure_pct` non cambiano. Il
Buy & Hold resta al 100% del capitale. La commissione d'ingresso del backtest è w·E·c, quella
del bot w·E·c/(1 + c): differenza dell'ordine di c². La quantità fissa del bot (`TRADE_QUANTITY`)
non è modellata. Con una quota diversa da 100 `sma_grid_vectorized` passa il lavoro a
`grid_search` (stessi risultati, più lento).

**Stop loss, take profit e trailing stop** (`stop_loss_pct`, `take_profit_pct`, `trailing_pct`;
predefinito spenti; in `StrategyParams`, `RsiMacdParams`, `VolatilityBreakoutParams`, `/api/backtest` e sito senza server)
nel bot valgono **solo se impostati** con `STOP_LOSS_PCT`, `TAKE_PROFIT_PCT` e `TRAILING_PCT`
(vedi «Strategia per nome, lente e stop nel bot»): con quelle variabili spente un backtest con stop non
descrive il bot. Nel backtest tutto passa da `quant_model.position_path`, unica fonte di rendimenti, costi, prezzi e
posizione effettiva:

- i livelli si misurano dal prezzo d'ingresso eseguito P_in (slippage compreso): stop a
  P_in·(1 − sl), target a P_in·(1 + tp);
- trailing: picco = massimo tra P_in e i massimi delle barre **precedenti** del trade (il massimo
  della barra t conta da t+1, niente look-ahead), stop a picco·(1 − tr); vale il più alto tra
  stop fisso e trailing;
- trailing sul canale (`trailing_channel_bars` = N, intero da 2 a 200, spento di default): il pavimento di
  ogni barra è il minimo dei minimi delle N barre **precedenti** (da 0 della serie, NaN prima di N barre); nel trade
  il livello parte dal pavimento dell'ingresso e prende il massimo con quello di ogni barra seguente, quindi non
  scende mai. Vale il più alto tra stop fisso, trailing in % e canale (a parità: stop, trailing, canale); motivo
  d'uscita `trailing_channel`, presente in `exit_reasons` solo con il canale acceso. Il livello all'ingresso può stare
  sopra il prezzo pagato (il minimo delle N barre prima può essere più alto dell'open d'ingresso): allora il trade esce
  subito, all'open, e paga le due commissioni;
- a ogni barra in posizione: se apre oltre lo stop o il target si esce **all'open** (gap); se il
  minimo tocca lo stop si esce allo stop, **anche se il massimo tocca il target** (regola
  prudente: dai soli OHLC non si sa cosa viene prima); se il massimo tocca il target, al target;
- con `next_open` la barra d'ingresso controlla solo minimo e massimo (si entra all'open); con
  `close` tutta la barra, gap compreso. Il livello P_in·(1 − sl) supera l'open quando lo
  slippage è maggiore di sl/(1 − sl), cioè sl < s/(1 + s) (con s = sl = 1% resta sotto, a
  0,9999·open): con `next_open` l'uscita da stop o trailing sulla barra d'ingresso è allora
  all'open (mai a un prezzo sopra l'open), come con `close`; il target non ha questo limite. Un'uscita nella barra d'ingresso è un trade
  nella stessa barra, con due commissioni: con `next_open` BUY e SELL hanno la stessa data; con
  `close` il BUY ha la data della barra prima (quella del segnale, al cui close si compra) e il
  SELL quella della barra dell'uscita. Con `close` ogni uscita protettiva ha la data della barra in
  cui avviene, mentre le uscite da segnale hanno quella della barra del segnale;
- la barra dell'uscita da segnale non si controlla (si vende all'open, prima del resto);
- dopo un'uscita protettiva **non si rientra** finché il segnale non torna a 0 e poi a 1: un
  segnale ancora a 1 a fine periodo non è un BUY in attesa (`pending_order`);
- l'uscita paga slippage e commissione come ogni vendita (anche al target); massimo o minimo
  mancanti valgono max(open, close) e min(open, close); servono le colonne `high` e `low`.

I trade hanno la colonna `reason` (`signal`, `stop_loss`, `take_profit`, `trailing_stop`; la
risposta JSON di `trades` resta `date`/`side`/`price`), `round_trips` ha `exit_reason` (None per
il trade aperto) e con stop attivi le metriche hanno `exit_reasons`, i trade chiusi per motivo.
Il Buy & Hold resta senza stop; la tabella dei costi e `window_returns` (walk-forward) usano gli
stessi stop. Nella tabella dei costi, con gli stop, lo slippage sposta il prezzo d'ingresso
eseguito e con lui i livelli: cambiano soprattutto le uscite per motivo, mentre `num_trades`
cambia al massimo di 1 (ogni tratto con segnale a 1 dà sempre un BUY e, se chiuso, un SELL; solo
l'ultimo trade può essere chiuso da uno stop in uno scenario e ancora aperto in un altro). Con stop
attivi `sma_grid_vectorized` passa il lavoro a `grid_search`. Un test di
prefisso (`tests/test_exits.py`) controlla che `backtest(dati[:t+1])` coincida con l'inizio di
`backtest(dati)`. Le uscite dentro la candela non usano dati di dettaglio («lente»):
è la regola prudente sui soli OHLC.

Il `PaperBroker` del bot usa la stessa regola per il **prezzo eseguito**: `SLIPPAGE_BPS`
(predefinito 0) lo sposta a prezzo × (1 + s) in acquisto e prezzo × (1 − s) in vendita, e la
commissione si paga su quel prezzo. A parità di prezzo di mercato il prezzo è quello del
backtest; quantità ed equity differiscono di frazioni minime, perché il broker tronca la
quantità a 6 decimali e lascia in cassa qualche centesimo. Ogni ordine riporta `price`
(eseguito), `reference_price` (di mercato) e `fee_bps` (commissione applicata); il conto si
valorizza al prezzo di mercato. Un BUY al 100% della liquidità tiene conto di slippage e
commissione del broker, quindi non viene rifiutato. Se un BUY dovuto non parte (liquidità
insufficiente, quantità non dimensionabile, ordine già rifiutato e non ancora da riprovare: si riprova solo se prezzo o costi scendono, o cambiano lato, quantità o cassa) il motivo
è in `last_signal.skipped` di `/api/status` e di `status.json` (`null` negli altri cicli).

Lo stato salvato (`broker.json`) scrive `slippage_bps`; uno stato più vecchio, senza il campo,
si carica con 0. A ogni ciclo di `tools/bot_once.py` commissione e slippage sono quelli della
configurazione (`FEE_BPS`, `SLIPPAGE_BPS`) per gli ordini successivi, con una riga nei log se
cambiano; gli ordini già salvati restano com'erano. Ritorno indietro: dopo un ciclo con questo
codice lo stato non si carica più con il codice precedente (gli ordini hanno campi che quello
non conosce); per tornare indietro vanno tolti `reference_price` e `fee_bps` da ogni ordine di
`broker.json` nel branch `bot-state`, oppure si riparte da un salvataggio precedente.

`SLIPPAGE_BPS` arriva al bot solo se l'ambiente gliela passa: `deploy/compose.yml` e il workflow
`pages.yml` elencano le variabili una per una e oggi non la contengono, quindi i bot in
esercizio restano a 0 finché il proprietario non la aggiunge lì.

Le prime barre, in cui gli indicatori non sono definiti (`warmup_bars`), non si valutano:
equity, metriche (`start`, `bars`), curva e Buy & Hold partono dalla prima barra con indicatori
pronti (o da `start`, se più tardi). `data_start` è la prima barra dei dati. Il backtest non
scarica storico in più: con `period=1y` e SMA 50 le barre valutate sono circa 200.

Il dettaglio del riscaldamento è in `to_dict()["warmup"]` (solo tipi Python; uguale
nel backtest a eventi, `EventBacktestResult.warmup`), da `BaseStrategy.warmup_report`:
`{"indicators": {nome: {"nan_bars", "first_valid", "first_valid_time"}}, "ready_bar"}`, con
`nan_bars` le barre NaN dell'indicatore su tutta la serie, `first_valid` la posizione della prima
barra definita e `first_valid_time` la sua data (None se mai definito), `ready_bar` la prima barra
con tutti gli indicatori definiti: su dati puliti è uguale a `warmup_bars()` (SMA 20/50: `sma_long`
da 49, RSI/MACD: `rsi`, `macd_z` e `sto`, pronti dalla 74). `nan_bars > first_valid` rivela NaN
dopo il riscaldamento (dati mancanti, finestre ferme). Nel riscaldamento, prima di `ready_bar`,
nessuna strategia di `strategy/` dà `signal` 1 (`tests/test_warmup.py`). A metà serie invece
`RsiMacdFuzzy`, senza tutti gli indicatori validi, mantiene lo stato: niente entrate né uscite da
segnale finché l'indicatore manca (un long resta aperto), mentre gli stop del backtest restano
attivi. `VolatilityBreakout` fa lo stesso: senza contrazione o canale niente entrata, senza la banda centrale o
il close niente uscita. Chi aggiunge a `generate_signals` colonne che non sono indicatori dichiara
`indicator_columns` (un nome assente è un errore).

Indicatori di `strategy/indicators.py`, dalle definizioni pubbliche e senza codice di
librerie: `atr` e `adx` (+DI, −DI, ADX) di Wilder con la sua media (`wilder_average`: seme = media
semplice delle prime n barre), `bollinger` (σ della popolazione), `donchian` (barra corrente
compresa: per una rottura si usa `upper.shift(1)`), `williams_r`, `cci` (costante 0,015), `obv` e
`mfi`. NaN fino alla prima finestra piena (ATR n−1, +DI/−DI n, ADX 2n−1, MFI n; OBV nessuno): `atr()`
prende TR₀ = H − L sulla prima barra, mentre dentro `adx` il TR parte dalla barra 1 come +DM e −DM,
con una sola maschera dei NaN per i tre. Su prezzi fermi i valori neutri (%R −50, CCI 0, MFI 50, DI
e DX 0, bande chiuse sul prezzo), anche con prezzi non esatti in binario come 1.1. Bollinger e CCI
si calcolano finestra per finestra con NumPy (non `rolling().std()`), così server (pandas 2) e
browser (pandas 3) danno gli stessi numeri anche dopo un salto di livello. OBV: una barra con close
o volume NaN vale NaN e non contribuisce (né la barra dopo un close NaN). `tests/test_indicators.py`: valori
calcolati a mano, NaN solo nel riscaldamento e valore alla barra t su `data[:t+1]` uguale a quello
sulla serie intera, con pandas 2 e 3. Nessuna strategia li usa ancora.

`execution="close"` (parametro di `StrategyParams`, di `/api/backtest` e del sito senza
server) esegue al close della barra del segnale, P(t) = close(t-1): è il «cheat-on-close» di
Backtrader, tenuto solo per confronto con i risultati precedenti.

### Parametri di `/api/backtest` e `/api/backtest/costs`

`engine` e `trade_quantity` valgono **solo per `/api/backtest`**: `/api/backtest/costs` e gli studi
restano col motore vettorizzato (li ignorano). Le risposte oltre 1 KB arrivano compresse (gzip) se il
client le accetta.

Senza parametri il backtest è quello della **configurazione del bot**: ogni parametro che manca
si prende da `settings` (variabili d'ambiente), quindi di base BTC-USD a 5 minuti sugli ultimi
5 giorni. Il sito senza server (`web/static_api.py`) ha gli stessi parametri e limiti; i suoi
predefiniti sono quelli di `Settings` senza variabili d'ambiente. Una richiesta rifiutata
dall'API (sempre **422**) è rifiutata anche dal sito senza server; il testo dell'errore è lo
stesso solo per i controlli fatti dal codice (periodo, intervallo, barre, capitale, finestre
incoerenti), non per quelli che FastAPI fa sui limiti numerici dei parametri.

Periodo e intervallo che mancano (`resolve_backtest_range`, uguale nei due):

| Nella richiesta | Si usa |
|---|---|
| né `period` né `interval` | quelli del bot (`DATA_INTERVAL`, `DATA_PERIOD` ridotto come fa il bot) |
| solo `period` | `interval=1d`, come prima che esistesse `interval` |
| solo `interval` | `DATA_PERIOD`, ridotto al massimo che la fonte dà per quell'intervallo |
| tutti e due | quelli chiesti; una combinazione non ammessa è un 422 (è ciò che manda la dashboard) |

Se il bot gira con un intervallo che il backtest non ha (`2m`, `90m`) o con un periodo fuori
elenco, la richiesta che non li indica riceve un 422 che lo dice («L'intervallo del bot
(DATA_INTERVAL=90m) non è tra quelli del backtest…»); con `interval` e `period` espliciti il
backtest funziona comunque.

| Parametro | Valori | Predefinito |
|---|---|---|
| `symbol` | da 1 a 20 caratteri | `SYMBOL` |
| `interval` | `1m`, `5m`, `15m`, `30m`, `60m`, `1h`, `1d`, `1wk`, `1mo` | `1d` se c'è `period`, altrimenti `DATA_INTERVAL` |
| `period` | `1d`, `5d`, `7d`, `1mo`, `60d`, `3mo`, `6mo`, `1y`, `2y`, `5y`, `10y`, `ytd`, `max` | `DATA_PERIOD` (ridotto come fa il bot se troppo lungo per l'intervallo) |
| `short_window` / `long_window` | 1–400 / 2–500 | `SHORT_WINDOW` / `LONG_WINDOW` |
| `initial_capital` | da 1 a 1e12 | `INITIAL_CAPITAL` |
| `fee_bps` / `slippage_bps` | 0–500 | `FEE_BPS` / `SLIPPAGE_BPS` |
| `execution` | `next_open`, `close` | `next_open` |
| `strategy` | `moving_average_crossover`, `rsi_macd_fuzzy`, `volatility_breakout` (elenco in `GET /api/strategies`); nessuna pulizia del testo, un nome sconosciuto è un 422 «strategy deve essere uno di […], ricevuto '…'» (valore tagliato a 40 caratteri, stesso testo nel sito) | `moving_average_crossover`, anche se il bot usa un'altra strategia |
| campi della strategia (con `strategy=rsi_macd_fuzzy`) | i 15 di `RsiMacdParams` (`rsi_window`, `macd_fast`, `macd_slow`, `macd_signal`, `sto_k`, `sto_smooth`, `norm_window`, `rsi_low`/`rsi_med`/`rsi_high`, `sto_low`/`sto_med`/`sto_high`, `sigma`, `threshold`) con i limiti di `/api/strategies`; un campo di un'altra strategia (per esempio `short_window` con RSI, o `rsi_window` senza `strategy`) è un 422 «parametri sconosciuti per …» | `STRATEGY_PARAMS` del bot se il bot usa quella strategia, altrimenti quelli della classe (nel sito sempre quelli della classe) |
| campi della strategia (con `strategy=volatility_breakout`) | `bb_window` 2–200 (20), `bb_k` oltre 0 fino a 10 (2), `squeeze_bars` 1–200 (20), `squeeze_pct` oltre 0 fino a 100 (5), `channel` 2–200 (20), `squeeze_mode` `absolute` o `relative` (`absolute`, maiuscole significative), `squeeze_recent` 2–100 (10), `squeeze_ref` 2–200 (20), `squeeze_drop_pct` 5–95 (60) | come per gli altri campi della strategia |
| `stop_loss_pct` / `trailing_pct` | maggiore di 0, minore di 100 | spenti (nel bot solo con `STOP_LOSS_PCT` / `TRAILING_PCT`) |
| `trailing_channel_bars` | intero da 2 a 200 | spento (nel bot solo con `TRAILING_CHANNEL_BARS`) |
| `take_profit_pct` | maggiore di 0, fino a 1000 | spento (nel bot solo con `TAKE_PROFIT_PCT`) |
| `position_size_pct` | maggiore di 0, fino a 100 | `POSITION_SIZE_PCT` limitata a 0–100; se è 0 va indicata (422 «il bot non investe: indica position_size_pct») |
| `engine` (solo `/api/backtest`) | `auto`, `vectorized`, `events` (ordini veri del `PaperBroker`, `strict=False`, stop compresi) | `auto`: `events` se la richiesta porta una `trade_quantity` > 0 o `sizer=volatility`, altrimenti `vectorized` (senza parametri, tutto come prima) |
| `trade_quantity` (solo `/api/backtest`) | numero finito ≥ 0 (0 = quota della cassa); > 0 con `engine=vectorized` è un 422 | 0; con `engine=events` `TRADE_QUANTITY` del bot (≤ 0 = quota) **solo se simbolo e candele sono quelli del bot** (2 BTC non sono 2 azioni SPY), altrimenti 0; nel sito senza server 0, come `Settings` |
| `sizer` (solo `/api/backtest`) | `auto`, `percent`, `fixed` (richiede `trade_quantity` > 0), `volatility` (solo col motore a eventi: con `engine=vectorized` è un 422); `trade_quantity` > 0 solo con `auto` o `fixed`; nessuna pulizia del testo | `auto` (quantità fissa con `trade_quantity` > 0, altrimenti quota); con `engine=events` `SIZER` del bot **solo se simbolo e candele sono quelli del bot** e la richiesta non porta una `trade_quantity` > 0 (che vince, come un `sizer` esplicito vince sulla `TRADE_QUANTITY` del bot); nel sito senza server `auto` |
| `risk_pct` / `atr_mult` (solo `/api/backtest`) | numeri finiti, maggiori di 0 e al massimo 100 (controllati anche con un altro `sizer`) | `SIZER_RISK_PCT` / `SIZER_ATR_MULT` del bot; nel sito senza server 1 / 2 |
| `atr_window` (solo `/api/backtest`) | intero da 1 a 500 | `SIZER_ATR_WINDOW` del bot; nel sito senza server 14 |
| `lens` (solo `/api/backtest` e `POST /api/jobs kind=backtest`) | `off`, `1m`, `5m`, `15m`, `30m`, `1h`, più fine delle candele del backtest; altro è un 422 «lens deve essere uno di […], ricevuto '…'» o «lens=… non è più fine delle candele del backtest» | `off` (nessuna chiave nuova nella risposta) |
| `rating_filter` (solo `/api/backtest` e `POST /api/jobs kind=backtest`) | `off`, `not_sell`, `buy` (spazi e maiuscole tollerati, vuoto = `off`); altro è un 422 «rating_filter deve essere off, not_sell o buy (vuota = off), ricevuto '…'» | `off` (nessuna chiave nuova nella risposta; costi e studi lo ignorano) |
| `costs_breakdown` (solo `/api/backtest`) | `true` o `false` (come FastAPI: anche `1`/`0`, `yes`/`no`, `on`/`off`; niente spazi ai bordi) | `false`: il campo `costs_breakdown` della risposta è `null`; con `true` lordo, commissioni, slippage e netto (fino a due backtest in più) |

- Le metriche si annualizzano con `bars_per_year(interval, mercato del simbolo)`: 365 × 288 per
  BTC-USD a 5 minuti, 252 × 7 per un'azione a 1 ora, 52 per le candele settimanali. Fa
  eccezione la serie mock intraday di azioni e forex: è continua 24/7, quindi il fattore si
  misura dalle date della serie (`bars_per_year=None`) invece che dalla seduta di borsa.
- La serie mock copre il periodo chiesto: una barra ogni 5 giorni di borsa per `1wk` (venerdì)
  e ogni 21 per `1mo` (fine mese).
- `/api/backtest` (e il sito senza server, con lo stesso modulo `web/report.py`) riporta anche
  `assumptions` — `data_source`, `data_warning` (vero con dati mock, anche di ripiego),
  `period_start`, `period_end`, `data_start`, `warmup_bars`, `bars`, `execution` (`mode` e `rule`,
  una frase), `fee_bps`, `slippage_bps`, `sizing` (`position_size_pct`, `trade_quantity_modeled:
  false`; con `engine=events` `position_size_pct` — None con la quantità fissa —, `trade_quantity` e
  `trade_quantity_modeled: true`), `stops`, `annualization` (`bars_per_year`, `method`: `market` o
  `measured`), `initial_capital`, `engine` (`vectorized` o `events`), `dataset_sha256` e `dataset_rows` — e
  `benchmark_metrics` (`total_return_pct`, `cagr_pct`, `annual_volatility_pct`, `sharpe_ratio`,
  `max_drawdown_pct` del Buy & Hold dello stesso periodo, con le stesse funzioni delle metriche
  della strategia). L'impronta è lo SHA-256 dei dati passati al backtest, riscaldamento compreso:
  indice in nanosecondi e OHLCV in float64, uguale con pandas 2 e 3; per i dati veri (snapshot,
  Yahoo) è la stessa nel browser e sul server, mentre la serie mock generata da Pyodide può
  differire all'ultima cifra (libm di WebAssembly) e avere un'altra impronta.
- `bars` (per il grafico dei prezzi): una voce per punto di `equity_curve`, con la stessa
  data, `open`, `high`, `low`, `close`, `sma_short` e `sma_long` (8 cifre significative; None se
  manca). Le medie vengono dai segnali del backtest (col motore a eventi da `generate_signals` sugli
  stessi dati): API e sito senza server le calcolano con lo stesso codice (`web/report.py`).
- `trade_levels` (solo con `stop_loss_pct`, `take_profit_pct`, `trailing_pct` o `trailing_channel_bars` accesi):
  una voce per riga di `round_trips`, nello stesso ordine, `{"first", "last", "stop", "target"}`. `first` e `last`
  sono posizioni in `bars` (estremi compresi), le barre su cui l'uscita è stata controllata; `stop` è
  `[[posizione, livello], …]`, una voce nuova solo quando cambia il livello attivo (`[]` senza stop); `target`
  è un numero o `null`.
- Con `engine=events` la risposta ha le stesse chiavi (`metrics`, `equity_curve`, `trades`,
  `round_trips`) più `rejected` e `skipped` (ordini rifiutati dal broker e ordini dovuti ma non
  inviati), elencati fino a 50 con il totale in `rejected_total` e `skipped_total`; gli ordini portano
  `quantity`, `fee` e `reason` (con il simbolo della richiesta), **senza `order_id`** (uuid casuali, che
  renderebbero diverse due risposte uguali). Le metriche dicono `engine`, `strict`, `sizing`
  (`fixed` o `percent`), `trade_quantity`, `rejected_orders`, `skipped_buys` e `skipped_sells`.
- La risposta riporta `symbol`, `interval`, `period` e `data_source` usati davvero. Con candele
  intraday le date della curva e dei trade hanno anche l'ora (`2026-11-27T13:35:00`), quindi
  sono tutte diverse.
- Storico intraday della fonte: `1m` fino a 7 giorni; `5m`, `15m`, `30m` fino a 60 giorni; `60m`
  e `1h` fino a 2 anni. Un periodo più lungo, un intervallo o un periodo fuori elenco, dati
  insufficienti per la media lunga o più di 20.000 barre danno **422** con il motivo nel campo
  `detail` (nel sito senza server lo stesso messaggio), mai un 500.
- Nel sito senza server lo snapshot dei prezzi è giornaliero: vale solo per `interval=1d`. Con
  gli altri intervalli il calcolo usa la serie mock e lo dichiara in `data_source`.
- `/api/status` riporta in `params` la configurazione del bot con gli stessi nomi
  (`short_window`, `long_window`, `fee_bps`, `slippage_bps`, `initial_capital`, `interval`,
  `period`, `position_size_pct`) più `trade_quantity`: passati tali e quali a `/api/backtest` sono
  una richiesta valida: con una quantità fissa (> 0) il motore `auto` usa quello a eventi, che la
  modella (prima veniva ignorata). Resta un 422 quando il bot non investe
  (`position_size_pct` 0: la quota deve essere maggiore di 0). `position_size_pct` è la quota che il bot
  investe davvero, `POSITION_SIZE_PCT` limitata a 0–100 (prima era il valore grezzo, e 150 dava
  422); `trade_quantity` è `TRADE_QUANTITY` se il bot la usa (> 0), altrimenti 0. C'è anche
  `sizer` (quello usato dal bot: `percent`, `fixed` o `volatility`), `risk_pct`, `atr_mult` e
  `atr_window` (i `SIZER_*`): con un bot a rischio fisso `sizer=volatility` porta il motore `auto` su
  quello a eventi.

### Trade e metriche

`BacktestResult.round_trips` (e `round_trips` nella risposta di `/api/backtest`) è la tabella dei
trade: ingresso e uscita, prezzi eseguiti, barre, rendimento lordo e **netto**
`(P_out / P_in)·(1 − c)² − 1`, PnL e commissioni in valuta, quantità, MAE/MFE da minimi e massimi,
`status` ed `exit_reason`. Il trade ancora aperto a fine periodo c'è, con `status = "open"`, valorizzato
all'ultimo close e con la sola commissione d'ingresso; non entra nelle statistiche
(`open_trades` lo conta). Win rate, guadagno e perdita medi, profit factor e `avg_trade_pct` si
calcolano sui netti: un trade a +0,05% lordo con 10 bps di commissione è una perdita di 0,15%.
Sempre sui netti (logica del riepilogo di TradeTracer): `expectancy_pct` = quota di vinti ×
guadagno medio − quota di persi × |perdita media|; `accuracy_magnitude_pct` = profitto lordo /
(profitto lordo + |perdita lorda|) e `accuracy_frequency_pct` = vinti / totale;
`max_consecutive_wins`, `best_trade_pct`, `worst_trade_pct`; `fragility_ratio` = (perdita di coda
massima / guadagno mediano dei vincenti) × (perdite di coda / trade), dove una perdita è di coda
se vale almeno 3 guadagni mediani (0 se non ce ne sono). Esempio: +2, +4, +6, −1, −15% →
expectancy −0,8%, accuracy 42,86% e 60%, fragility 0,75.
Con meno di 30 round-trip `sample_warning` è vero: il campione è troppo piccolo per fidarsi di
win rate ed expectancy. La risposta dell'API (e del sito senza server) aggiunge
`expectancy_ci95_pct` e `win_rate_ci95_pct`: intervalli bootstrap al 95% (2000 ricampionamenti
dei PnL netti per trade, seme fisso 12345, `None` con meno di due trade). In Python
`res.metrics` li contiene solo se chiesti, `backtest(data, confidence=True)` (o
`compute_metrics(…, confidence=True)`): griglia e genetico non li calcolano.
Altre metriche: `exposure_pct` (quota di barre in posizione), `calmar_ratio` (CAGR / |max
drawdown|), `max_drawdown_duration_bars` (barre consecutive sotto il massimo precedente) e il
Sortino con la downside deviation standard, `√(media(min(eccesso, 0)²))` su tutte le barre
(prima era la deviazione standard dei soli rendimenti negativi: sul mock SPY SMA 20/50 passa
da 0,13 a 0,16, sul mock BTC-USD da 1,897 a 1,899).

Nel JSON (`to_dict`, API e sito senza server) le date sono `YYYY-MM-DD` con dati giornalieri e
data e ora in formato ISO con dati intraday, dove la sola data sarebbe uguale per tutte le barre
di un giorno.

**Lente sulle barre ambigue** (solo Python, non in API e sito). Una barra in posizione è
ambigua quando, senza gap all'apertura, il minimo tocca lo stop (fisso o trailing) e il massimo il
target: dalla sola candela non si sa cosa è venuto prima e vale la regola prudente (stop).
`backtest(dati, lens=candele_fini, lens_interval="1d")` (anche `position_path(..., lens=...,
lens_interval=...)` e il backtest a eventi) usa candele più fini (colonne `high` e `low`, per esempio
a 5 minuti per barre giornaliere) **solo per quelle barre**.

- Finestra della barra t: [inizio di t, min(inizio di t+1, inizio di t + durata)), con la durata da
  `lens_interval` (`"5m"`, `"1h"`, `"1d"`, `"1wk"`, `"1mo"`… o un `pd.Timedelta`; da un giorno in su è
  di calendario, quindi il giorno da 23 ore dell'ora legale resta un giorno: questo vale per un indice
  con fuso; con l'indice UTC senza fuso, quello che produce il fetcher, `"1d"` sono 24 ore fisse, perché in
  UTC l'ora legale non c'è). Mai le sottocandele della
  barra dopo; con la durata l'esito di una barra non dipende né dalle barre successive né
  dall'inizio della valutazione. Senza `lens_interval` l'ultima barra non usa la lente (`unresolved`).
- Controllo: almeno una sottocandela, nessun valore mancante, massimo >= minimo, e la lente deve
  **riprodurre gli estremi della barra** (massimo e minimo uguali entro la tolleranza relativa 1e-6):
  se fuori sono incoerenti, se non li raggiungono sono incomplete, perché i dati mancanti farebbero
  vincere il livello che si vede. In entrambi i casi regola prudente.
- Si percorrono in ordine: decide la prima sottocandela che tocca **un solo** livello, allo stop o al
  target come sempre. Non decidono (regola prudente): una sottocandela che tocca entrambi i livelli e,
  con il trailing, una sottocandela che prima della decisione supera il picco d'inizio barra. La
  regola del trailing resta per barra (picco dai massimi delle barre precedenti): aggiornarlo dentro la
  barra solo sulle barre ambigue renderebbe le regole diverse tra barre ambigue e no.
- Livelli d'inizio barra, gap all'apertura all'open, le altre barre non cambiano.
- Limiti: con sessioni a cavallo della mezzanotte (futures, alcuni cambi: la barra giornaliera ha la
  data del giorno ma la sessione comincia la sera prima) o con dati prima dell'apertura e dopo la
  chiusura nella lente, le sottocandele nella finestra non sono la sessione della barra: escono dagli
  estremi o non li riproducono e vale la regola prudente.

Con la lente le metriche hanno `lens` = `{"used", "ambiguous_bars", "resolved", "unresolved"}` (`used`
vero se ci sono stop attivi; `unresolved` sono le barre ambigue decise dalla regola prudente); senza
lente la chiave non c'è e i risultati sono identici al bit.

**Rispetto al Buy & Hold, profilo di rischio e mesi.** La risposta di `/api/backtest` (anche dei lavori
`kind=backtest` e del sito senza server, che usano la stessa `web/report.py`) ha tre chiavi in più, calcolate a
posteriori sull'equity già pronta: `res.metrics`, la griglia e il genetico non cambiano, e i campi di prima sono
identici (`tests/test_relative_months_integration.py`).

- `relative_metrics`: rendimenti **per barra** della strategia e del Buy & Hold della
  stessa curva (`benchmark_curve`, stesso capitale e periodo), dalla prima barra in cui il Buy & Hold è investito
  (t0 + 1, dopo il riscaldamento); `beta` = cov/var, `alpha_annual_pct` = alfa di Jensen (media eccesso strategia −
  beta × media eccesso B&H) × barre l'anno, `correlation`, `tracking_error_pct` = deviazione dei rendimenti attivi ×
  √barre l'anno, `information_ratio` = media/deviazione dei rendimenti attivi × √barre l'anno, con le stesse barre
  l'anno e lo stesso tasso privo di rischio di Sharpe e Sortino (con le candele intraday sono metriche per candela).
  Sotto 30 barre si calcolano lo stesso con l'avviso «stime poco affidabili»; l'IR non è definito con un tracking
  error sotto lo 0,01% annuo (`RELATIVE_MIN_TRACKING_ERROR_PCT`: una strategia sempre investita ha beta 1 e alfa 0,
  e col motore a eventi resterebbe solo rumore di arrotondamento). Metodo e note sono nella risposta.
- `risk_profile`: per la strategia **e** per il Buy & Hold tempo sotto il massimo del
  drawdown peggiore (dall'ultima barra al massimo al primo ritorno a quel massimo; «non recuperato» se a fine
  periodo è ancora sotto), tempo medio dei drawdown recuperati, recovery factor (rendimento / |max drawdown|) e una
  classe con **soglie nostre, dichiarate nella risposta** (`thresholds`, `rules`) e da tarare: prudente se max
  drawdown < 10% **e** volatilità annua < 15%, aggressivo se max drawdown > 25%, altrimenti intermedio; recupero
  veloce sotto 20 barre, lento oltre 100, medio in mezzo. La classe si decide sui valori mostrati (2 decimali), così
  numero e classe coincidono; sotto 30 barre nessuna classe («non classificato: meno di 30 barre»,
  `RISK_UNCLASSIFIED_TEXT`). Le soglie sono in barre: con candele a 5 minuti «lento» vuol dire poche ore, e la
  pagina mostra anche i giorni.
- `monthly_summary`: dalle righe di `monthly_returns` (stessi numeri), il primo e l'ultimo
  mese sempre parziali (`partial_months`), media aritmetica dei mesi interi e di tutti i mesi per strategia e Buy &
  Hold, mesi interi positivi e composto (= rendimento totale della curva). Meno di 3 mesi: nessuna media sui mesi
  interi (`note`); indice non di date: nessun mese (`MONTHLY_NO_MONTHS_TEXT`).

### Backtest a eventi

`backtest/event_driven.py` rifà il backtest barra per barra con lo **stesso `PaperBroker` del
bot** e gli stessi passi di `TradingEngine.run_cycle` (segnale -> `Target` -> `RiskManager` ->
`Sizer` -> `Executor`), come Zipline Reloaded e Backtrader: serve a verificare il vettorizzato.
Anche nel sito senza server, con `engine=events`: il broker non importa più `config` all'avvio.

```python
from backtest.event_driven import parity_report, run_event_backtest
res = run_event_backtest(strategia, dati)                    # quota della cassa dei parametri
res = run_event_backtest(strategia, dati, trade_quantity=2)  # quantità fissa, come TRADE_QUANTITY
res = run_event_backtest(strategia, dati, volatility={"risk_pct": 1, "atr_mult": 2, "atr_window": 14})  # SIZER=volatility
parity_report(strategia, dati, strict=False)                 # confronto con BaseStrategy.backtest
```

- `strict=True` (predefinito): a ogni barra la strategia riceve solo `dati[:t+1]`; è O(n²).
  Tempi misurati (mock BTC-USD a 5 minuti): SMA 1,5 s per 1440 barre e 6,9 s per 6048; RSI/MACD 6,3 s
  e 38 s. Per serie lunghe usa `strict=False`, che calcola i segnali una volta (0,1 s) e dà lo stesso
  risultato per le strategie senza look-ahead (`tests/test_lookahead.py`); strict serve a provarlo.
  In entrambe un segnale NaN è un errore, come per il bot.
- Inizio: la barra più tarda tra il riscaldamento (`warmup_bars()`), `start` e l'ultima della serie
  più corta che la strategia accetta (`metrics["signal_min_bars"]`): prima la strategia rifiuta i
  dati (`InsufficientDataError`), come con il bot. Per ogni strategia di `strategy/`
  `signal_min_bars` = `warmup_bars()` + 1 (`tests/test_strategy_contract.py`), quindi l'inizio è
  quello del vettorizzato (RSI/MACD: riscaldamento 74, 75 barre, partenza dalla barra 74);
  `parity_report` fa comunque partire il vettorizzato dalla stessa barra.
- `next_open`: la decisione del close di t−1 si esegue sulla barra t al prezzo di riferimento
  (open, o close precedente se manca), con la data di t; la quantità si calcola lì, al prezzo
  d'esecuzione (ordine a controvalore). `close`: equity di t registrata, poi ordine al close di t.
  Un segnale che cambia sull'ultima barra è `pending_order`.
- Stop loss, take profit e trailing stop con la stessa regola per barra del vettorizzato
  (`_bar_exit`): con `next_open` si esegue all'open la decisione di t−1, poi, in posizione, si
  controlla la barra (sulla barra d'ingresso niente gap e stop a min(livello, open)), poi l'equity al
  close, poi la decisione di t; con `close` il controllo parte dalla barra dopo l'ordine, gap compreso.
  L'uscita è un SELL al livello X inviato al broker (eseguito a X·(1 − s), con commissione e motivo
  `stop_loss`, `take_profit` o `trailing_stop`), che non passa dal controllo del rischio; nessun
  rientro finché il segnale non torna a 0 (e niente BUY in attesa). Metriche `exit_reasons` e, con
  `lens=`, `lens`, come il vettorizzato. Servono `high` e `low`. Il bot applica gli stop della
  strategia solo se impostati (`STOP_LOSS_PCT`, `TAKE_PROFIT_PCT`, `TRAILING_PCT`), con la regola di
  questo motore con `close` (vedi «Strategia per nome, lente e stop nel bot»); lo stop delle protezioni del bot (`RISK_STOP_LOSS_PCT`) è
  al ciclo, al prezzo di mercato: qui è un `RiskManager` che chiede la vendita, e il SELL porta il
  motivo del target, `risk_stop_loss` (in `trades`, `round_trips` ed `exit_reasons`, che nel backtest
  a eventi ha anche questa chiave). Le note del rischio, per barra, sono in `risk_notes`.
- Quale bot rappresenta: con `close`, dati giornalieri e `strict` coincide ordine per ordine con
  `run_cycle` chiamato una volta per barra, per qualunque coppia di finestre: bot e backtest
  valutano dalla stessa barra (`TradingEngine.bars_needed` = `warmup_bars() + 1`, o di più se la
  strategia lo chiede, come `signal_min_bars`). Il bot calcola il segnale sulle candele chiuse, per
  ogni intervallo, ed esegue all'ultimo prezzo, con una decisione per ciclo e non per barra: su
  GitHub Actions una per candela oraria (`pages.yml` usa `DATA_INTERVAL: 1h`); sulla VM, con
  candele da 5 minuti e un ciclo di 60 s, si valuta circa 5 volte per candela, ma il segnale si
  ricalcola solo a candela nuova. Quel ritmo qui non è modellato.
- Dimensionamento come il bot: quantità fissa se `trade_quantity` > 0 (<= 0 vuol dire quota, come
  `TRADE_QUANTITY`), altrimenti `position_size_pct` della cassa (predefinito quello della strategia).
  La quota segue il vettorizzato e `/api/backtest`: 0 < quota <= 100, altrimenti `ValueError` (il bot
  limiterebbe 150 a 100; la sua quota effettiva è `resolve_position_size(None, POSITION_SIZE_PCT)`).
  Un BUY rifiutato (cassa insufficiente) va in `rejected`; come nel bot (stesso `Executor`) si riprova solo se prezzo o costi scendono, o cambiano lato, quantità o cassa.
- `risk`: un `RiskManager` che riceve prezzo e conto (predefinito `NoRisk`) e, in `RiskContext`,
  `bar` (data ISO della barra su cui si decide), `equity` (cassa + posizione × close, valori esatti
  del broker: la stessa della curva) ed `entry_price` (prezzo eseguito dell'ultimo BUY se la posizione
  è aperta, altrimenti None). Una decisione con `target` None e `note` (protezione voluta, non un
  blocco) quando era dovuto un BUY dà una voce in `skipped` con la nota come motivo. Dopo uno stop delle
  protezioni (`risk_stop_loss`) il bot non rientra finché il segnale non torna a 0: nel backtest **ogni
  barra con segnale a 1** di quell'attesa è un BUY dovuto e non inviato, quindi una voce in `skipped` con
  la nota e una in più in `skipped_buys` (non sono ordini persi, è l'attesa voluta). `DataGuard`, che
  controlla provenienza ed età dei dati, qui non ha senso ed è un `ValueError`.
- Risultato: equity da cassa e posizione del broker, ordini veri (`trades` con quantità, commissione
  e la data della barra d'esecuzione, la stessa del registro del broker), Buy & Hold e metriche come il
  vettorizzato, con `engine = "events"`, `sizing`, `rejected_orders`, `skipped_buys` e
  `skipped_sells` (ordini dovuti e non inviati: una voce per barra). `round_trips` dagli ordini:
  somma dei `pnl` = equity finale − capitale; `net_pct` = pnl / (controvalore + commissione
  d'ingresso), quindi (1 + `net_pct`) è quello del vettorizzato diviso (1 − c²).

**Parità.** Su SPY 2y giornaliero e BTC-USD 5d a 5 minuti, con `next_open` e `close`, per ogni
strategia di `strategy/` (anche RSI/MACD con finestre corte), commissione 0–500 bps, slippage 0–20 bps,
quota 100%, 50% e 30% e prezzi moltiplicati fino a 1e5: stessi trade (date e lati), prezzi uguali al
bit, stesso ordine in attesa. L'equity differisce solo per due regole note, dimostrate in
`expected_event_equity`:

- il vettorizzato toglie all'ingresso w·E·c, il broker paga la commissione sul controvalore,
  w·E·c/(1 + c). Dentro ogni trade il broker vale quindi (1 − w) + w·G/(1 − c²) invece di
  (1 − w) + w·G (G = crescita della quota investita): con w = 1 il fattore è esattamente
  (1 − c²)^−ingressi, con w < 1 sta tra 1 e quello (circa w·c² per ingresso);
- il broker compra la quantità ideale q* = w·E/(P·(1 + c)) arrotondata per difetto al milionesimo,
  q = ρ·q*: allora V_b = 1 − w·ρ + w·ρ·G/(1 − c²). L'effetto cresce con prezzo / capitale e con gli
  ingressi: con BTC ×1e5 e w = 30% senza questa correzione lo scarto sarebbe ~1e-3.

`parity_report` calcola l'equity attesa con le quantità vere del broker e controlla che siano quelle
ideali arrotondate (`max_quantity_gap` tra 0 e 2e-6). Senza correzioni lo scarto arriva a 3,75e-6
(BTC, 15 ingressi a 5 bps) e a 7e-4 e oltre con 100–500 bps; con le correzioni è al massimo 1,7e-14
su 144 combinazioni, a qualunque prezzo (tolleranza dei test 1e-9, `tests/test_event_driven.py`). Con `execution="close"` e
`strict=True` il backtest a eventi coincide, barra per barra e ordine per ordine, con
`TradingEngine.run_cycle` chiamato sugli stessi dati giornalieri (quota 100% e 60%, quantità fissa,
rischio fisso per trade con tetto 100% e 30%; SMA 10/30, 5/20 e 8/21, anche con il segnale già a 1
sulla prima barra valutata).

Con gli stop (`tests/test_event_stops.py`): stop loss, take profit, trailing e tutti e tre insieme ×
`next_open`/`close` × commissione 0–500 × slippage 0–20 × quota 100/50/30 su SPY (griglia ridotta su
BTC a 5 minuti), più RSI/MACD e dati con barre ambigue e lente: stessi trade, stessi motivi, prezzi
uguali al bit, stesso ordine in attesa; equity con le stesse due correzioni entro 1e-9 (sulle 256
combinazioni dei test al massimo 3,5e-13; nella verifica indipendente del QA il massimo è 2,6e-10, con
slippage di 150 bps). Un'uscita nella barra d'ingresso (2892 trade nella griglia) è un
ingresso e un'uscita nella stessa barra: `in_market` resta 0 e `expected_event_equity(...,
same_bar=...)` la conta con la stessa formula.

### Dimensionamento per volatilità

Con `SIZER=volatility` (spento per predefinito) a ogni BUY si rischia una quota fissa
della cassa: lo stop teorico è a `SIZER_ATR_MULT` × ATR di Wilder (`SIZER_ATR_WINDOW` candele) della
**candela del segnale**, quindi

    quantità = cassa × SIZER_RISK_PCT / 100 / (SIZER_ATR_MULT × ATR)

al massimo `POSITION_SIZE_PCT` % della cassa (al netto di commissione e slippage), per difetto a 6
decimali. Esempio: cassa 10 000, rischio 1%, stop a 2 × ATR 50 → 100 / 100 = 1 unità; con ATR 25 → 2
unità. Più il mercato si muove, meno si compra; con ATR minuscolo o nullo comanda il tetto, identico a
`POSITION_SIZE_PCT`. Il capitale del rischio è la cassa: il BUY parte solo da posizione nulla, quando
cassa ed equity coincidono. Lo stop serve solo a dimensionare: né il bot né il backtest lo piazzano. È la
regola dello stop su multipli dell'ATR unita al dimensionamento per rischio (quota a rischio / distanza
dello stop, per difetto); formula e codice scritti da zero (`core/pipeline.VolatilitySizer`).

- Niente look-ahead: il bot calcola l'ATR sulle candele chiuse (mai su quella in formazione); il backtest
  a eventi lo calcola una volta sulla serie intera e lo legge alla barra del segnale (t − 1 con
  `next_open`, mai la barra d'esecuzione; t con `close`). Wilder è causale: stesso valore sulla stessa
  serie; con finestre che partono da barre diverse la differenza si riduce di un fattore (w−1)/w a ogni
  barra (w = `SIZER_ATR_WINDOW`). Il bot scarica il suo periodo (`DATA_PERIOD`), non tutta la storia del
  backtest: fra i due può restare una piccola differenza finché non passano molte barre.
  `tests/test_volatility_sizer.py` prova l'uguaglianza ordine per ordine sulla stessa serie.
- Senza ATR (meno di `SIZER_ATR_WINDOW` candele con high, low e close) il BUY salta con il motivo
  («BUY saltato: ATR(14) di … non disponibile sulla candela del segnale …»), uguale nei due motori.
- Solo motore a eventi: con `sizer=volatility` il motore `auto` di `/api/backtest` diventa `events`,
  `engine=vectorized` è un 422 e `parity_report` è un `ValueError`. Le ipotesi della risposta
  (`assumptions.sizing`) dicono `sizer`, `risk_pct`, `atr_mult`, `atr_window` e la regola; commissioni e
  Buy & Hold restano quelli di sempre. Stessi parametri nei lavori (`POST /api/jobs?kind=backtest`) e
  nel sito senza server (predefiniti di `Settings`: 1, 2, 14).
- `deploy/compose.yml` e i workflow non passano `SIZER*`: in produzione resta spento finché non si
  decide di accenderlo.

### Consenso tecnico

`GET /api/rating?symbol=SPY&timeframes=15m,1h,1d` (entrambi facoltativi: simbolo del
bot, tutti i timeframe) dà un riepilogo «a consenso» per 15 minuti, 1 ora e 1 giorno: 21 indicatori di
`strategy/indicators.py` votano +1 (compra), 0 o −1 (vende) sull'**ultima candela chiusa** (la regola
del bot: chiusa sia adesso sia all'ora del download, così una candela presa dalla cache mentre si formava
non vota; senza l'ora del download l'ultima resta aperta); quelli non calcolabili (riscaldamento, MFI senza volume) non
contano. Saldo = (compra − vende)/votanti: neutro entro ±0,1, «forte» oltre ±0,5, con almeno 8 votanti
(altrimenti «dati insufficienti»). Votanti, in ordine: SMA ed EMA 10/20/50/100/200 (close sopra o sotto),
RSI 14 (30/70), stocastico 14/3/3 (20/80 e K contro D), CCI 20 (±100), ADX 14 (sopra 20, +DI contro −DI),
Williams %R 14 (−80/−20), MACD 12/26/9 (istogramma), MFI 14 (20/80), Bollinger 20/2 (fuori dalle bande),
Parabolic SAR, Ichimoku 9/26/52/26 (nube e tenkan/kijun) e ATR trailing stop 14/3; i dettagli sono nel
docstring di `strategy/rating.py`. Regole scritte da zero, ispirate alla descrizione pubblica dei
«Technical Ratings» di TradingView: i numeri possono differire dai suoi. Gruppi: `moving_averages` (medie,
Ichimoku, PSAR, ATR stop) e `oscillators` (gli altri otto).

Nella risposta anche i **pivot** classici e di Fibonacci dall'ultima candela giornaliera chiusa (solo
quando 1d è fra i timeframe chiesti). Storia scaricata: 1 mese a 15 minuti, 3 mesi a 1 ora, 2 anni
giornaliera, con un fetcher a parte (cache di 5 minuti) che non cambia la fonte dell'ultimo download del
bot; al massimo 2 richieste insieme (oltre: 503 con `Retry-After: 5`) e un solo WARNING per tipo
d'errore di download. Un timeframe che non si scarica resta `available: false` con il motivo;
`data_warning` è vero sulla serie simulata. Nel sito senza server (`web/static_api.rating`) c'è solo il
giornaliero, dallo snapshot (con la sua ora, `updated_at` di `data/index.json`) o dalla serie mock (ultima
candela aperta): 15m e 1h restano «solo con il server». API e sito danno la stessa risposta e gli
stessi testi d'errore (`tests/test_rating.py`). È una lettura tecnica, non un consiglio né una previsione.

**Filtro facoltativo del bot (`RATING_FILTER`).** Spento per predefinito (nessun download). Con
`not_sell` il bot invia un nuovo BUY solo se il consenso giornaliero non è «vendita» né «vendita forte»;
con `buy` solo con «acquisto» o «acquisto forte». Consenso non disponibile (dati di ripiego, dati
insufficienti, errore) = niente BUY. Vendite, stop del bot e posizioni aperte non lo consultano mai, e
il bot lo chiama per ultimo, solo per un BUY che partirebbe (dopo il blocco per la qualità delle candele e
l'attesa dell'incrocio). Il BUY negato è «saltato» (`skipped` e `risk_note` del segnale, log «Filtro del
consenso su …»), non un blocco degli ordini; il consenso si riusa per 15 minuti. Stato in `/api/status` → `rating_filter` (null se spento) e nel segnale
`rating_filter` (`label`, `score`, `bar`, `allowed`) nei cicli in cui il filtro ha valutato.

**Il filtro nel backtest.** `rating_filter` (`off`, `not_sell`, `buy`) di `GET /api/backtest`, dei lavori
`kind=backtest` e del sito senza server applica al backtest la stessa regola del bot. L'etichetta della giornata D
(`strategy.rating.daily_rating_labels`, stessa regola di `summarize`) vale dalla prima barra con orario ≥ D + 1 giorno
(la chiusura di `last_closed`, senza il minuto di margine). Un BUY eseguito sulla barra i passa solo se l'etichetta
in vigore su i è ammessa dalla modalità: nel giornaliero l'etichetta di t decide il BUY nato dal segnale di t ed eseguito
su t + 1. Negato è un «BUY saltato», ritentato a ogni barra finché il segnale resta a 1; etichetta mancante = nessun BUY.
Vendite, stop e posizioni aperte non lo consultano; dopo uno stop il tratto con segnale a 1 resta «già entrato», come nel
bot. L'ultima barra non si filtra (è `pending_order`). Dati: col giornaliero il consenso usa le stesse barre del
backtest; con altri intervalli (intraday, ma anche 5d, 1wk e 1mo) il server scarica le candele 1d (2 anni) dal fetcher
del consenso del bot. Senza server, con la serie simulata, un download fallito, vuoto o illeggibile il filtro resta
**spento**: la risposta è 200, `assumptions.rating_filter` ha `used: false` e il motivo («filtro spento, nessun BUY
saltato»). Spento (predefinito) nessun download e nessuna chiave nuova, tranne il campo `rating_filter: "off"` in
`metrics.params`; acceso, `assumptions.rating_filter` (`mode`, `used`, `reason`, `daily`, `data_source`, `rule`) e
`metrics.rating_skipped_buys`. Costi e studi lo ignorano, come `lens` e `engine`. In Python: campo `rating_filter` di
`StrategyParams`, `RsiMacdParams` e `VolatilityBreakoutParams`, `backtest(..., rating_daily=candele_1d)` e `run_event_backtest(..., rating_daily=...)`;
un `rating_filter` acceso senza `rating_daily` è un `ValueError`. La dashboard ha il menu «Filtro del consenso
(giornaliero)», che «Usa la configurazione del bot» imposta come il bot.

### Endpoint di controllo protetti

`POST /api/bot/*` richiede l'header `X-API-Key: <CONTROL_API_KEY>` quando la
variabile è impostata. Nella dashboard la chiave si inserisce in alto a destra.

```bash
curl -X POST -H "X-API-Key: $CONTROL_API_KEY" https://quant.<IP-con-i-trattini>.sslip.io/api/bot/start
```

#### Ordini con nome fisso e comandi d'emergenza

**`client_id`.** Ogni ordine del bot ha un `client_id` fisso, `AAAAMMGG-HHMM-SIMBOLO-lato-regola`, con
data e ora UTC della **candela chiusa che ha dato il segnale** (non l'ora del ciclo), il lato in minuscolo
(`buy`/`sell`) e la regola (il nome della strategia; `manual_flatten-<Idempotency-Key>` per «Chiudi tutto e ferma», legato al comando e non alla candela; senza chiave, l'ora del comando), per esempio
`20240305-1400-BTC-USD-buy-moving_average_crossover`. `Order.id` resta casuale. Prima di inviare, l'`Executor`
cerca il `client_id` fra gli ordini del broker: se c'è già non invia e scrive nel log «ordine già inviato» con il
`client_id` (`signal["skipped"]` lo dice); il `PaperBroker` fa lo stesso controllo anche dentro `place_order`, sotto
il lock, quindi due motori sullo stesso broker non mandano due ordini. Gli ordini senza `client_id` (backtest a
eventi, sito senza server) restano com'erano: la chiave `client_id` non c'è nel loro JSON. Il `client_id` protegge due motori che vedono lo stesso broker e la stessa candela rifatta dopo un crash; due
processi sullo stesso archivio SQLite li ferma invece il blocco dell'archivio (il secondo ha gli ordini sospesi), e
due copie separate di `status.json` e `broker.json` sono due conti distinti. Il `client_id` sta nel
conto salvato (`broker.json`, archivio SQLite, colonna `raw` della tabella `orders`).

**Esito incerto.** Un broker vero, dopo un timeout o un errore di rete successivo all'invio, solleva
`OrderOutcomeUnknown` (non è uno stato d'ordine: `ORDER_STATUSES` non cambia). Il motore rilegge conto e ordini:
se c'è un ordine con quel `client_id` usa quello (posizione aggiornata, nessun secondo invio); se non c'è, nessun
nuovo invio, il simbolo entra in `uncertain_symbols`, avviso nel log (ERROR) e in `/api/status`, e i nuovi ordini
su quel simbolo (anche le vendite) sono saltati con il motivo in `signal["skipped"]` (non è `orders_blocked`). Il
blocco si toglie solo a mano: `POST /api/bot/unblock?symbol=SPY` (protetto; il simbolo è nella query, non nel corpo,
perché CORS ammette solo `X-API-Key` e `Idempotency-Key`; 404 se non è bloccato, 422 se il simbolo non è valido) o il
pulsante «Sblocca SIMBOLO» (con conferma). Il `PaperBroker` non produce mai un esito incerto: l'opzione
`simulate_unknown_next` serve solo ai test e non è raggiungibile da configurazione o API. Alpaca e ccxt restano
segnaposto, il broker predefinito resta `paper`.

**«Chiudi tutto e ferma» e `kill_switch`.** `POST /api/bot/flatten` (protetto, `Idempotency-Key`
facoltativo come per `run-once`: un doppio tocco con la stessa chiave vende una volta) salva `kill_switch = true`,
ferma il bot e vende l'intera posizione al prezzo dell'ultimo ciclo (`last_prices`, slippage del broker come per
ogni vendita) con motivo `manual_flatten`. Con `kill_switch` attivo nessun nuovo BUY (anche dopo un riavvio o la
presa della staffetta); vendite, stop delle protezioni e uscite della strategia passano. `POST /api/bot/resume`
(protetto) lo toglie, ma non riavvia il bot: serve «Avvia». Senza posizione: solo fermo e `kill_switch`. Sul server
di riserva con la VM su `flatten` risponde 409 come `run-once`; se un ciclo non finisce entro 60 s risponde 409 senza
vendere (il `kill_switch` resta attivo). Il `kill_switch` è il campo dello stato che si chiamava già così
(non è una variabile d'ambiente). Dopo «Riprendi» un BUY con lo stesso `client_id` di uno già eseguito nella stessa
candela resta «già inviato»: il BUY torna possibile dalla candela successiva.

**Dove restano `kill_switch` e `uncertain_symbols`.** `/api/status` e `status.json` li riportano (`kill_switch`
booleano, `uncertain_symbols` elenco di `{symbol, client_id, side, since}`; `engine.status()` non cambia). Si
ricaricano da: archivio SQLite (`STATE_DB_PATH`, colonne `snapshots.kill_switch` e `snapshots.uncertain_symbols`,
aggiunte da sole agli archivi vecchi) e `status.json` del branch `bot-state` (un valore di forma sbagliata ferma
la run con l'errore in pagina: mai una ripartenza con il blocco tolto). Limiti:

- **VM:** il blocco resta dopo un riavvio solo se `STATE_DB_PATH` è acceso, e oggi sulla VM non lo è (serve la
  variabile e un volume in `deploy/compose.yml`): senza archivio un riavvio riparte da un conto nuovo con
  `kill_switch` spento, come già succede al conto. Accenderlo è una voce a parte.
- **Staffetta su Render:** la VM espone `kill_switch` in `/health` (fuori da `standby`, che legge la sentinella);
  la sonda lo legge e, alla presa del bot, Render lo copia nel suo motore (solo da spento ad acceso, mai il
  contrario). Se Render si riavvia mentre la VM è già giù, non lo sa. Premuto su Render, vale su Render finché non
  si riavvia (come lo stop a mano).
- **Salvataggio:** `uncertain_symbols` si salva a fine ciclo; un crash proprio lì lo perde, ma il `client_id`
  protegge comunque la stessa candela. Il `kill_switch` si salva prima e dopo la vendita d'emergenza.
- I pulsanti «Chiudi tutto e ferma», «Riprendi» e «Sblocca» non ci sono nel sito senza server; le righe
  «Interruttore d'emergenza» e «Ordini bloccati (esito incerto)» sì, da `status.json`.

### Approvazione su Telegram

Con `BOT_MODE=approval` il bot non invia da solo gli ordini della strategia: li prepara e chiede un tocco su
Telegram. Con `BOT_MODE=auto` (predefinita, anche se vuota) tutto resta com'è: gli ordini partono da soli.

- **Variabili** (solo d'ambiente, mai nei file, nei log, nei messaggi, in `/api/status` o nella dashboard):
  `BOT_MODE` (`auto` | `approval`; altro = errore all'avvio), `APPROVAL_TTL_MINUTES` (predefinito 10, da 1 a 60),
  `TELEGRAM_BOT_TOKEN` e `TELEGRAM_CHAT_ID` (servono insieme). Con `BOT_MODE=approval` senza token e chat l'avvio
  scrive un ERROR e nessun nuovo ordine della strategia parte; protezioni e uscite delle protezioni restano attive.
- **Il giro.** Segnale, protezioni e dimensionamento come oggi, poi l'ordine è *preparato* (stato `pending_approval`,
  nome fisso, scadenza) e arrivano due messaggi in testo semplice: i dettagli (simbolo, lato,
  quantità, prezzo della candela, motivo, protezioni, stato del conto e la scritta SIMULAZIONE finché il broker è
  `paper`), poi una riga con l'ora di scadenza e i tasti «✅ Proceed» e «❌ Leave it».
- **«Proceed»** entro la scadenza: ricontrollo di protezioni (su una copia del loro stato), kill_switch e budget
  sui prezzi di adesso; se passano l'ordine parte con lo stesso nome fisso, altrimenti un messaggio dice il motivo.
  La quantità preparata non si ridimensiona: se non è più pagabile l'ordine è rifiutato. Dopo la scadenza, su un
  ordine già chiuso o con un secondo tocco la risposta è «scaduta» e nessun ordine parte (il passaggio da attesa a
  invio è atomico: un doppio tocco fa un solo ordine). «Leave it» annulla; la stessa proposta non si rifà
  finché il segnale non cambia lato o non scrivi `/repropose`.
- **Comandi** (solo dalla chat `TELEGRAM_CHAT_ID`; altre chat sono ignorate e scritte nel log senza il contenuto
  né l'id; comandi più vecchi della scadenza ignorati): `/status`, `/repropose` (ricontrolla il segnale sui prezzi
  di adesso e, se vale, fa una preparazione nuova con un nome fisso nuovo), `/stop` (Chiudi tutto e ferma, con un tasto di conferma valido per la scadenza) e `/resume`.
- **Protezioni e uscite.** `RISK_STOP_LOSS_PCT`, i limiti giornalieri e «Chiudi tutto e ferma»
  partono senza approvazione e vengono solo notificate. Le vendite della strategia, i BUY e le uscite di
  `STOP_LOSS_PCT`/`TAKE_PROFIT_PCT`/`TRAILING_PCT` chiedono l'approvazione: per queste ultime lo stato delle
  uscite non avanza finché non si decide, la candela si ricontrolla a ogni ciclo e la vendita approvata avviene al
  prezzo di adesso, non al livello dello stop (nel backtest è al livello: differenza nota, vedi `tests/test_bot_exits.py`).
- **Lettura.** Long polling (`getUpdates`), niente webhook, e solo dal bot attivo (la VM, oppure Render dopo la
  presa della staffetta; con la VM su Render non interroga Telegram). Due lettori sullo stesso bot danno HTTP 409,
  segnalato in `/api/status`. Se Telegram non risponde: nessun ordine nuovo in approvazione, posizioni
  sorvegliate e protezioni attive, avviso nei log e in `/api/status["approval"]["telegram"]` (`ok`, `last_error`,
  `last_ok_at`); nessun errore ferma il bot.
- **Riavvio.** Gli ordini in attesa si salvano nello stato (archivio SQLite, colonna `snapshots.approvals`, e
  `status.json`); dopo un riavvio quelli scaduti si chiudono con un messaggio e nessuno parte da solo.
- **Notifiche** (anche con `BOT_MODE=auto`, se Telegram è configurato): ordini eseguiti o rifiutati, errore del
  ciclo (solo se il testo cambia) e dati non affidabili (e quando tornano buoni).
- **Il backtest non simula le approvazioni**: le considera tutte date (riga «Approvazioni» nelle ipotesi di
  `/api/backtest`, nel sito statico e nella dashboard).

Limiti noti: `deploy/compose.yml`, `render.yaml` e i workflow non passano `TELEGRAM_*`, `BOT_MODE` e
`APPROVAL_TTL_MINUTES` (come per Alpaca: vanno aggiunti da chi distribuisce, e a `config/bot.json`); sul bot orario
di GitHub Actions non c'è polling, quindi `approval` funziona solo con la VM o con Render (lì `bot_once.py` non
propone nulla, chiude le scadute e lo scrive nei log); un'attesa preparata sulla VM non esiste su Render (tocco →
«scaduta»); il budget di perdita del giorno si applica quando l'ordine è preparato e non si ricalcola con
«Proceed»; i prezzi di «Proceed» vengono dal fetcher con cache fino a `min(LOOP_INTERVAL_SECONDS, 300)` secondi;
chiudendo il server la lettura in corso di `getUpdates` può durare fino a 35 secondi prima di finire.

### Esecuzione locale

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env                                   # poi modifica i valori
uvicorn main:app --reload --port 10000                 # http://localhost:10000
pytest -q                                              # test (dati mock, offline)
```

### Dati: provenienza e blocco degli ordini

Se Yahoo non risponde il fetcher usa la serie mock, ma lo dichiara: `/api/status`
(campo `data`) e `/api/data-health` riportano fonte richiesta, fonte usata,
ultima candela ed età. Con dati mock di ripiego o troppo vecchi il bot calcola
il segnale ma **non invia ordini** (`orders_blocked` nel segnale), nemmeno le vendite:
con dati vecchi una posizione aperta resta aperta finché i dati tornano validi, perché
un'uscita decisa su prezzi sbagliati non è più sicura di un'entrata. Un ordine rifiutato
(liquidità insufficiente) non si ripete a ogni ciclo: si riprova solo se prezzo o costi scendono, o cambiano lato, quantità o cassa.

**Solo candele chiuse.** A ogni ciclo il bot scarta l'ultima candela se è ancora in
formazione, per qualunque intervallo (prima solo per quelli intraday, e sempre l'ultima anche se
già chiusa). L'ultima candela conta come chiusa solo se inizio + durata + un minuto di margine (al
massimo un quinto della durata) è passato sia per l'orologio del bot sia per l'ora in cui i dati
sono stati scaricati (`fetched_at`): dati ripresi dalla cache, scaricati un attimo prima della
chiusura, non chiudono la candela; senza l'ora del download l'ultima candela resta aperta (al
massimo una candela di ritardo). Se c'è già una candela più nuova, quella prima è chiusa. Una
candela `5d` vale 7 giorni di calendario (5 giorni di borsa): regola prudente, per non usarla prima
che finisca. La candela in formazione non si usa mai: se le candele chiuse sono meno di
`TradingEngine.bars_needed` — le barre con cui il backtest valuta la prima barra, `warmup_bars() + 1`
della strategia (per l'incrocio di medie `long_window`; prima erano `long_window + 1`, e con un
segnale già a 1 il bot comprava una barra dopo il backtest), o di più se `generate_signals` le
rifiuta (misurate la prima volta che succede, o dichiarate dalla strategia con `InsufficientDataError`;
per RSI/MACD bastano `warmup_bars() + 1`) — il bot non calcola il segnale e non
invia ordini (`orders_blocked`: «dati insufficienti: N candele chiuse, ne servono M», che conta
anche in `blocked_cycles`).
`/api/data-health` lo dice con la stessa regola, sugli stessi dati che ha appena scaricato
(`closed_bars`, `bars_needed`, motivo in `orders_blocked`, `ok: false`) e risponde **503**: il
controllo `curl -f` dopo il deploy fallisce anche in questo caso, ed è voluto (il bot non
opererebbe). Una
candela chiusa già valutata non si ricalcola: il segnale si riusa (`signal_reused`; senza VM la
chiave `signal_key` passa da un'esecuzione all'altra in `status.json`). La chiave contiene
l'ultima candela chiusa e il suo close, un'impronta delle ultime `long_window + 1` close (una
correzione di Yahoo anche sulle candele precedenti fa ricalcolare), strategia, parametri, un'impronta
del codice del modulo della strategia (un deploy che lo cambia fa ricalcolare) e la versione delle
regole del motore (`SIGNAL_KEY_VERSION`). Prezzo del conto, controllo del rischio e confronto con la
posizione si rifanno a ogni ciclo, così un ordine sospeso parte appena i dati tornano validi, anche
nella stessa candela. Cosa cambia:

- **BTC 1h** (bot senza VM, un ciclo all'ora al minuto 17): stesse decisioni di prima quando Yahoo
  dà la candela in corso. Se Yahoo è in ritardo e l'ultima candela è già chiusa, ora la si usa
  (prima si valutava quella precedente): il segnale arriva un'ora prima. Sulla VM, con un ciclo al
  minuto, il calcolo del segnale si fa una volta per candela invece di 60.
- **Azioni giornaliere** (per esempio `SPY`, `1d`): prima il segnale usava la candela di oggi con
  un close non definitivo durante la seduta. Ora si usa l'ultima seduta chiusa. Per le candele
  giornaliere, settimanali e mensili `yfinance` restituisce la data locale della borsa alle 00:00
  senza fuso, che il bot legge come 00:00 UTC: la seduta di oggi conta come chiusa dalla mezzanotte
  UTC dopo (più il minuto di margine), cioè 3-4 ore dopo la chiusura delle 16:00 di New York (le 19:00
  d'inverno, le 20:00 d'estate). Gli ordini partono al primo ciclo dopo quell'ora. Per settimanale e
  mensile vale la stessa regola (un mese conta 31 giorni: un febbraio si chiude per il bot tre giorni dopo).
- **Azioni intraday** (`1h` con il fuso di New York): l'ultima candela della seduta (15:30) dura
  solo mezz'ora, ma il bot la tratta come un'ora: la usa dalle 16:31 di New York.
- Limite: con una fonte che dà dati in ritardo (per esempio di 15 minuti) l'ora del download non
  basta a sapere se l'ultima candela è definitiva; se la fonte poi corregge il close, la chiave
  cambia e il segnale si ricalcola, ma un ordine già partito resta.

```bash
python -m utils.data_health                 # 0 = Yahoo sano, 1 = fonte bloccata o vecchia
curl -f https://<servizio>/api/data-health  # 503 quando il bot non invierebbe ordini
```

**Una regola sola per ciclo e controllo.** Ciclo e `/api/data-health` contano le candele
chiuse con la stessa funzione, `TradingEngine.data_readiness(data, info)` → (candele chiuse, motivo
o `null`). Se la strategia rifiuta anche tutti i dati scaricati perché sono troppo pochi
(`InsufficientDataError`, sottoclasse di `ValueError` in `strategy/quant_model.py`), il ciclo lo
mostra come «dati insufficienti: M candele chiuse, ne servono N» (ordini sospesi, conta in
`blocked_cycles`), non come errore del ciclo; ogni altro `ValueError` della strategia resta un errore.
`/api/data-health` non chiama la strategia: prima del primo ciclo il minimo è `warmup_bars() + 1`. In
`/api/status`, `params.short_window` e `params.long_window` valgono `null` per una strategia senza
medie mobili (RSI/MACD) e `strategy_params` riporta tutti i parametri della strategia in uso.

**Protezioni del bot, spente per predefinito.** Tre variabili, `0` o vuote = spente; un
valore non numerico, negativo, ≥ 100 (le percentuali) o non intero o oltre 10 000 (le candele) blocca
l'avvio:

- `RISK_MAX_DRAWDOWN_PCT`: il bot segue il picco dell'equity, cioè cassa + posizione × **close
  dell'ultima candela chiusa** (valori esatti del broker; come `close[t]` nel backtest a eventi: un
  crollo della sola candela in formazione non conta). Quando l'equity scende di questa percentuale o
  più sotto il picco, **niente nuovi BUY** per `RISK_COOLDOWN_BARS` candele (obbligatorio ≥ 1 con il
  drawdown acceso). La pausa vale per la candela dell'evento e per le `RISK_COOLDOWN_BARS` candele
  chiuse dopo. Si conta sulle candele **viste** dal bot, non sui cicli (sulla VM, un ciclo al minuto,
  una candela da 1h conta una volta) e nemmeno sul tempo trascorso: se GitHub salta delle run, la
  pausa dura di più, mai di meno. È voluto: le candele di borsa non sono a intervalli regolari
  (weekend, festivi), e contare per tempo si allontanerebbe dal backtest, che conta per indice.
  Durante la pausa il picco non si aggiorna; finita la pausa riparte dall'equity di quel momento.
- `RISK_COOLDOWN_BARS`: anche da sola, una **chiusura in perdita** (posizione da > 0 a 0 con l'equity
  sotto quella di prima dell'acquisto, commissioni comprese) fa partire la stessa pausa. Se durante
  una pausa per perdita scatta anche il drawdown, la pausa diventa per drawdown (picco fermo, poi
  riparte a fine pausa): ogni pausa finisce, al più tardi dopo 2 × `RISK_COOLDOWN_BARS` + 1 candele, e
  con il conto piatto e l'equity ferma dopo `RISK_COOLDOWN_BARS` + 1.
- `RISK_STOP_LOSS_PCT`: **stop del bot**. Con una posizione aperta, se il prezzo del ciclo è ≤ prezzo
  d'ingresso (quello eseguito del BUY, slippage compreso) × (1 − stop/100), il bot vende tutto: è un
  SELL normale, **al ciclo e al prezzo di mercato** di quel ciclo (il prezzo del ciclo, non il close
  chiuso), con commissione e slippage. L'ordine porta il motivo `risk_stop_loss` (`reason` in
  `broker.json`, nella tabella `orders` dell'archivio e nella colonna `order_reason` di `equity.csv`):
  lo storico distingue lo stop delle protezioni da un SELL del segnale e da `stop_loss`, lo stop della
  strategia (nel backtest e, con `STOP_LOSS_PCT`, nel bot). Poi non rientra finché il segnale non torna a 0 (un nuovo incrocio, non lo
  stesso segnale di prima).

La pausa e lo stop non fermano mai le vendite e **non sospendono gli ordini**: `orders_blocked` resta
`null` e `blocked_cycles` non sale (nessuna e-mail per una pausa voluta). Il motivo è in
`risk_note` del segnale (presente solo con le protezioni accese) e nei log (avviso quando la nota cambia,
informazione quando si ripete a ogni ciclo); lo stato in
`/api/status` → `risk` (`null` se spente): `max_drawdown_pct`, `cooldown_bars`, `stop_loss_pct`,
`peak_equity`, `drawdown_pct`, `paused`, `pause_reason` (`"drawdown"`, `"loss"` o `null`),
`pause_bars_left`, `stopped_out`, `last_note`. Con dati di ripiego o vecchi gli ordini sono già sospesi
da `DataGuard` e le protezioni non guardano quei prezzi (non aggiornano il picco e non contano la
candela). Due regole diverse per lo stop, dichiarate: quello del **bot** scatta al ciclo, sul prezzo
di mercato del ciclo (può uscire sotto il livello se il prezzo è già sceso oltre); quello del
**backtest a eventi** scatta dentro la candela, al livello. Sulla VM lo stato delle protezioni vive in
memoria (si azzera a ogni riavvio, come il conto), salvo con `STATE_DB_PATH` (archivio, vedi
«Variabili d'ambiente»); senza VM passa da una run all'altra in `status.json` (vedi la sezione 2a).

**Limiti della giornata e budget di perdita, spenti per predefinito.** Due variabili,
`RISK_DAILY_LOSS_PCT` e `RISK_DAILY_PROFIT_PCT` (percentuali tra 0 e 100 escluso, vuote o `0` = spente;
testo, `nan` o fuori limiti bloccano l'avvio):

- **Risultato della giornata** = equity attuale (anche non realizzata) / equity al **close della prima
  candela chiusa della giornata** − 1. La giornata è la **data UTC** per le crypto (mezzanotte UTC), per il
  forex e per i simboli senza calendario (per esempio `.MI` e i futures `=F`: niente regola delle 17:00 di
  New York), e la **data della seduta** della borsa per NYSE/Nasdaq, Tokyo e Hong Kong (`utils/market_calendar.py`,
  `session_day`). Con candele **giornaliere** ogni candela è una giornata nuova e il risultato è sempre 0:
  i limiti non scattano mai, valgono davvero solo con candele intraday (il bot orario di GitHub Actions,
  se salta delle run, vede la prima candela del giorno più tardi: la giornata parte da lì).
- **Limite raggiunto** (perdita ≥ `RISK_DAILY_LOSS_PCT` o guadagno ≥ `RISK_DAILY_PROFIT_PCT`): con una
  posizione aperta il bot vende tutto **al prezzo del ciclo**, come per `RISK_STOP_LOSS_PCT`, con motivo
  `risk_daily_loss` o `risk_daily_profit` sull'ordine; **niente nuovi BUY fino alla prima candela della
  giornata dopo**, quando il riferimento riparte. Se nello stesso ciclo scatta anche lo stop del bot
  (`RISK_STOP_LOSS_PCT`) vince lo stop (`risk_stop_loss`). Il segnale non cambia: il rientro del giorno dopo
  non aspetta un nuovo incrocio.
- **Budget di perdita (solo con `RISK_DAILY_LOSS_PCT` acceso)**: prima di ogni BUY,
  `perdita_giorno = max(0, 1 − equity / equity di inizio giornata)` e
  `rischio_nuovo = quantità × (prezzo d'ingresso − livello di stop) / equity di inizio giornata`. Il livello
  di stop è il **più vicino** fra `STOP_LOSS_PCT`, `RISK_STOP_LOSS_PCT` e lo stop ATR del dimensionamento
  `volatility` (`SIZER_ATR_MULT` × ATR). Se `perdita_giorno + rischio_nuovo` supera il limite la quantità
  scende finché ci sta (per difetto a 6 decimali, poi `fit_quantity`); se resta 0 o sotto 1e-6 unità il BUY
  salta con il motivo `risk_daily_budget`. Il prezzo d'ingresso è quello eseguito con lo slippage, senza
  commissioni. Con la perdita del giorno già uguale o oltre il limite e almeno uno stop acceso, anche il BUY
  fermato dal limite porta il motivo `risk_daily_budget`; **senza nessuno stop** il controllo non si fa, la
  quantità non cambia e `risk_note` dice «budget del giorno non calcolabile senza stop».
- Con `execution="next_open"` il backtest a eventi decide a fine candela e compra alla successiva: il BUY
  usa lo stato di giornata della candela del segnale.

Stato in `/api/status` → `risk` e nella riga «Protezioni» della dashboard; **solo con un limite acceso**
compaiono `daily_loss_pct`, `daily_profit_pct`, `day`, `day_start_equity`, `day_return_pct`, `daily_hit`
(`null`, `"loss"` o `"profit"`) e, con il limite di perdita, `daily_budget` (ultimo esito del budget);
spenti, le chiavi sono quelle di prima. Lo stato salvato (`status.json`, archivio) resta `version` 1 con
chiavi facoltative. Il backtest vale solo col motore a eventi: `/api/backtest` (e `POST /api/jobs` con
`kind=backtest`, e il sito senza server) accetta `daily_loss_pct` e `daily_profit_pct` con gli stessi
limiti; con `engine=vectorized` risponde **422**, con `engine=auto` passa al backtest a eventi come per il
dimensionamento `volatility`. Nel backtest gli stop disponibili per il budget sono `stop_loss_pct` della
strategia e lo stop ATR di `sizer=volatility`; le metriche hanno `exit_reasons` anche con i motivi
`risk_daily_loss` e `risk_daily_profit`. Senza i parametri tutto resta come prima.

### Seconda strategia e ottimizzazione genetica

Sugli stessi dati mock (2 anni: 504 sedute per SPY, 730 giorni 24/7 per BTC; 10.000; 5 bps):

| Dati | Strategia | Rend. % | CAGR % | Sharpe | Max DD % | Trade | Buy & Hold % |
|---|---|---:|---:|---:|---:|---:|---:|
| SPY | SMA 20/50 | 1,06 | 0,59 | 0,11 | −14,48 | 9 | 13,96 |
| SPY | RSI/MACD fuzzy | 6,25 | 3,62 | 0,30 | −19,11 | 16 | 17,43 |
| BTC-USD | SMA 20/50 | 46,94 | 22,91 | 1,18 | −15,26 | 14 | 68,10 |
| BTC-USD | RSI/MACD fuzzy | 36,09 | 18,70 | 0,99 | −13,70 | 27 | 82,75 |

Esecuzione all'open della barra dopo il segnale (`next_open`). Con `execution="close"`, la
regola usata fino alla rev. 48, le stesse righe davano rendimento 0,69 / 5,03 / 48,42 / 38,54.

Ogni riga è valutata dalla fine del riscaldamento dei propri indicatori (`warmup_bars`: 49
barre per SMA 20/50, 74 per RSI/MACD), e il Buy & Hold parte dalla stessa barra, compra con
la stessa regola e paga la commissione d'ingresso: per questo è diverso tra le due strategie
(455 e 430 barre valutate su SPY, 681 e 656 su BTC-USD). Prima il Buy & Hold partiva dalla
barra 0 (1,08% su SPY, 81,42% su BTC-USD), con 49 o 74 barre che la strategia non poteva usare.
Per confrontare strategie diverse sullo stesso periodo: `backtest(data, start="2025-06-01")`.

Sono dati sintetici: la tabella mostra che le due strategie funzionano con lo stesso
backtest, non che una renda più dell'altra sul mercato vero. Sul mock SPY la griglia SMA
(90 combinazioni) trova 30/71 con Sharpe 1,23; l'algoritmo genetico (seme 7, 110
valutazioni) trova 25/56 con Sharpe 1,35, in campione. Griglia, griglia vettorizzata e genetico
valutano tutti i candidati dallo stesso inizio: la fine del riscaldamento più lungo dello spazio
dei parametri (qui la barra 110 per la griglia, che arriva a long 111, e la 119 per il genetico,
che arriva a 120), o `start` se è più tardi. Con lo stesso inizio del genetico
(`start=data.index[119]`) la griglia dà 30/71 con Sharpe 1,24. Prima di questa regola ogni coppia
era valutata dal proprio riscaldamento, cioè su periodi diversi (30/71 con 1,17 e 30/70 con 1,25).
Una coppia in griglia può quindi dare un risultato diverso dal suo backtest da sola.

### Strategia per nome, lente e stop nel bot

**Strategia per nome**. Le strategie si registrano da sole
(`BaseStrategy.__init_subclass__`, solo quelle che dichiarano `params_class`): oggi
`moving_average_crossover` (predefinita), `rsi_macd_fuzzy` e `volatility_breakout`. `GET /api/strategies` (pubblico, nessun
calcolo; nel sito senza server `static_api.strategies()`, uguale) dà per ognuna etichetta, descrizione,
studi ammessi e campi propri con tipo, limiti e predefinito (un parametro `type: "choice"` porta le sue
`choices` e nessun `min`/`max`). Il parametro `strategy` vale per
`/api/backtest`, `/api/backtest/costs`, gli studi e `POST /api/jobs`, con i campi della strategia nella
query (tabella dei parametri sopra). Training/test e griglia cercano coppie di medie mobili: con un'altra
strategia sono un 422 («Lo studio training/test vale solo per strategy=moving_average_crossover…», tranne training/test con `strategies=`),
anche nel sito; Monte Carlo, studio del segnale e più simboli valgono per tutte. Il bot sceglie la
strategia con `STRATEGY` e `STRATEGY_PARAMS`; all'avvio (anche in `tools/bot_once.py`, cioè nei log
della modalità senza VM) una riga INFO dice quale gira: «Strategia del bot: 'rsi_macd_fuzzy', parametri
rsi_window=7, …». Nella pagina il menu «Strategia» viene dal catalogo: con RSI/MACD 5 campi in vista e
gli altri 10 in «Altri parametri della strategia».

**Breakout dopo contrazione** (`volatility_breakout`, long-only, solo candele chiuse). Entrata: una contrazione di
volatilità sulle barre fino a t−1 e il close di t sopra il massimo più alto delle `channel` barre t−channel … t−1.
Uscita: close sotto la media di `bb_window` close. Con `squeeze_mode=absolute` (predefinita) la contrazione è una
larghezza di Bollinger (sup − inf)/media·100 al più `squeeze_pct` su ognuna delle ultime `squeeze_bars` barre
(`bb_k`, `squeeze_bars`, `squeeze_pct`); con `relative`, la deviazione standard massima delle ultime
`squeeze_recent` barre almeno `squeeze_drop_pct`% sotto quella massima delle `squeeze_ref` barre precedenti
(`squeeze_recent`, `squeeze_ref`, `squeeze_drop_pct`). `bb_window` e `channel` valgono per entrambe; i parametri
dell'altra modalità sono controllati ma non hanno effetto. Servono `max(bb_window + squeeze_bars, channel) + 1`
barre (assoluta) o `max(bb_window + squeeze_recent + squeeze_ref, channel) + 1` (relativa).
**Con le soglie predefinite su candele giornaliere opera di rado o mai, mentre su candele intraday il 5% assoluto
non filtra quasi niente**: sulle serie mock giornaliere il 5% assoluto non dà nessun trade o pochissimi (nessuno su
SPY a 5 anni, un acquisto su BTC-USD a 5 anni) e il 60% relativo solo pochi; sulle candele mock da 5 minuti a 1 ora
quasi tutte le bande sono più strette del 5%, quindi la modalità assoluta opera come un semplice breakout del canale.
Adattare la soglia al mercato e alle candele e guardare il numero di trade. Una strategia senza trade ha punteggio 0 e può vincere un confronto
training/test contro candidati in perdita: `min_round_trips` lo impedisce. Lo stato ricorda l'entrata: se la candela
d'entrata uscisse dai dati caricati dal bot con il trade aperto, il segnale ripartirebbe da 0 (stesso limite di
RSI/MACD).

**Lente**. Con take profit e stop loss (o trailing) una candela può toccare
entrambi i livelli: la regola prudente sceglie lo stop. Con `lens=5m` (o `1m`, `15m`, `30m`, `1h`, più
fine delle candele) l'API scarica quelle candele (il massimo che Yahoo dà entro il periodo:
`utils.data_fetcher.max_period`, per esempio 60 giorni a 5 minuti) e guarda quale livello arriva prima;
le barre fuori dalla lente o con candele incoerenti restano alla regola prudente e si contano
(`metrics.lens`: `ambiguous_bars`, `resolved`, `unresolved`). `assumptions.lens` dice cosa è stato usato
(candele, date, fonte, impronta SHA-256) o perché no, sempre con risposta 200 e regola prudente: senza take
profit e stop (nessun download), candele simulate («non sono di mercato»: con `DATA_SOURCE=mock` e
**sempre nel sito senza server**, che non scarica nulla e dà la stessa risposta), download fallito, nessuna
candela nel periodo, candele incomplete o con date illeggibili. Con `dataset=` la lente si scarica
comunque di nuovo (la sua impronta è nelle ipotesi).

**Stop della strategia nel bot**. Con `STOP_LOSS_PCT`, `TAKE_PROFIT_PCT` o
`TRAILING_PCT` il bot applica gli stop della strategia con la regola del backtest (`EXIT_BOT_RULE` in
`core/pipeline.py`): si controllano solo le candele **chiuse dopo quella dell'acquisto** (mai quella in
formazione), con la stessa funzione per barra dei backtest (gap all'apertura → uscita all'open; stop e
target nella stessa candela → stop, contata in `prudent_bars`; trailing dal massimo delle candele
precedenti), e la vendita è un SELL al livello, come un ordine di stop già al broker (eseguito dal
`PaperBroker` con slippage e commissione, motivo `stop_loss`, `take_profit` o `trailing_stop`). È il
backtest a eventi con `execution="close"`: con un ciclo per candela coincidono ordine per ordine (test in
`tests/test_bot_exits.py` e `tests/test_strategy_lens_exits_integration.py`, anche con RSI/MACD). Dopo un'uscita
nessun rientro finché il segnale non torna a 0 su dati veri. Con dati di ripiego, vecchi o archivio
sospeso il controllo aspetta il ciclo buono successivo (le candele non si saltano); la staffetta che
blocca gli ordini rimanda l'uscita al ciclo dopo. Lo stato viaggia in `last_signal.strategy_exit`
(archivio SQLite sulla VM, `status.json` senza VM: dopo un riavvio si riprende da lì; se manca, si
ricostruisce e si controlla dalla candela chiusa successiva, mai all'indietro). `/api/status` ha la
chiave `strategy_exits` (null con gli stop spenti, l'unica chiave nuova) con livelli, posizione, ultima
uscita e la regola; la pagina la mostra nelle righe «Uscite della strategia» e «Ultima uscita della
strategia».

Differenza da `RISK_STOP_LOSS_PCT` (stop delle protezioni): quello si controlla **al ciclo**,
sul prezzo del ciclo, e vende al prezzo di mercato (motivo `risk_stop_loss`); `STOP_LOSS_PCT` si controlla
**dentro le candele chiuse** e vende al livello. Possono stare accesi insieme (all'avvio un INFO lo dice):
esce per primo quello che scatta prima, e dopo lo stop della strategia le protezioni vedono la posizione già
chiusa (pausa per chiusura in perdita compresa).

Limiti noti:
- l'uscita al livello è simulata dopo il fatto: con il ciclo orario può arrivare fino a un'ora dopo la
  candela (di più con dati vecchi o la staffetta), al livello o all'open, mai a un prezzo migliore;
- la candela dell'acquisto non si controlla: un tocco dello stop dopo l'acquisto ma nella stessa candela,
  con ritorno sopra il livello, non fa uscire; se il prezzo resta sotto si esce al gap della candela dopo;
- con candele da 5 minuti e un ciclo all'ora gli stop guardano tutte le candele chiuse, il segnale solo
  l'ultima: la parità esatta con il backtest vale con un ciclo per candela;
- niente lente nel bot (le candele con stop e target vanno sullo stop); Yahoo dà la lente a 1 minuto per 7
  giorni e a 5 per 60: su backtest lunghi la lente copre solo la parte recente;
- in produzione (`deploy/compose.yml`, `.github/workflows/pages.yml`) `STRATEGY`, `STRATEGY_PARAMS` e gli
  stop della strategia non sono passati: il bot resta medie mobili senza stop finché non si aggiungono.

### Griglia di parametri: ciclo contro versione vettorizzata

`sma_grid_vectorized` calcola tutte le coppie SMA in un'unica matrice numpy e dà gli
stessi risultati di `grid_search` (un backtest per coppia). `tools/bench_grid.py` lo
verifica e misura i tempi (5 ripetizioni; ogni misura dura almeno 0,5 s):

| Mock SPY 5 anni, 1260 barre, 617 coppie | Tempo per griglia (mediana) | Scarto | Picco memoria |
|---|---:|---:|---:|
| Ciclo (`grid_search`) | 3,12 s | 7,9% | 1,0 MB |
| Vettorizzata (`sma_grid_vectorized`) | 0,031 s | 13,2% | 82,2 MB |

I tempi dipendono dalla macchina e dal suo carico (questi sono di una sessione cloud condivisa,
dove lo scarto tra le ripetizioni supera a volte il 10%): conta il rapporto, non il valore
assoluto. Il ciclo costruisce a ogni backtest anche la tabella dei trade, che la versione
vettorizzata non calcola. Circa 100× più veloce, al prezzo di più memoria (matrici coppie × barre): con griglie
molto grandi sulla VM conviene dividerle a blocchi. Profilo con
[flameox](https://github.com/morluto/flameox) e py-spy: il ciclo spende il tempo
nell'overhead di pandas di ogni singolo backtest.

```bash
python tools/bench_grid.py                                   # esce con 1 se i risultati differiscono
pip install flameox py-spy
flameox capture --provider py-spy --operation rank_cpu_hotspots -- python tools/bench_grid.py --mode loop --repeat 1
```

### Confronto con Vibe-Trading e studi fuori campione

[Vibe-Trading](https://github.com/HKUDS/Vibe-Trading) (MIT) è un secondo motore di backtest
indipendente. Si installa in un ambiente separato (Python ≥ 3.11) e si confronta così:

```bash
python3.11 -m venv ~/.venvs/vibe && ~/.venvs/vibe/bin/pip install vibe-trading-ai
python tools/compare_external.py --vibe-python ~/.venvs/vibe/bin/python    # 0 = differenze in tolleranza
```

QTS e Vibe-Trading eseguono entrambi all'open della barra dopo il segnale; i dati del
confronto hanno in più open(t) = close(t-1), così il prezzo è lo stesso anche con
`execution="close"`. La chiusura forzata di fine backtest di Vibe-Trading viene addebitata
anche a QTS. **Confronto da rieseguire**: i numeri che seguono sono della rev. 48, quando QTS
eseguiva al close del segnale e sottraeva la commissione invece di moltiplicarla; con la nuova
formula non sono stati ricalcolati. Sul mock BTC-USD 2 anni (SMA 20/50, 5 bps) l'equity finale
differiva dello 0,0010%, sul mock SPY 5 anni (SMA 10/30, 10 bps) dello 0,0033%, con gli stessi trade.

Nel walk-forward il Buy & Hold di ogni finestra segue le regole del backtest: compra sulla
seconda barra della finestra con la stessa esecuzione, commissione e slippage, e non vende
(prima era close su close senza costi).

In ogni fold del walk-forward (e nel periodo finale) tutti i candidati si valutano sullo stesso
tratto del training, da `training_evaluated_from` = max(inizio del training, barra in cui è pronto
il candidato con il riscaldamento più lungo), come in `holdout_validation`: le medie lunghe non
pagano più le barre piatte del riscaldamento. Cambia qualcosa in ogni fold il cui training parte
prima che sia pronto il candidato più lento e, con `training="expanding"` (training sempre dalla
barra 0), in tutti i fold; un fold «rolling» che parte dopo resta com'era. `training_start` resta
l'inizio dei dati del training; con meno di 2 barre da valutare è un errore. Sui mock di 5 anni
(griglia corte 5–50 × lunghe 50–200, 400/150 barre, finale di 150, 5 bps; riscaldamento più lungo
199 barre, SMA 200) lo Sharpe fuori campione passa:

| Simbolo | `training="rolling"` (predefinito) | `training="expanding"` |
|---|---|---|
| SPY | 1,04 → 0,90 | 0,84 → 0,90 |
| BTC-USD | 0,52 → 0,09 | 0,65 → 0,15 |
| RESEARCH | 0,17 → 0,57 | 0,15 → 0,57 |

In rolling cambiano solo i fold con il training che parte prima della barra 199 (i primi due), in
expanding possono cambiare tutti. Il periodo finale non cambia in nessuno dei sei casi: in rolling il
suo training parte dopo il riscaldamento, in expanding è valutato dalla barra 199 ma la scelta resta
la stessa.

```python
from strategy.research import walk_forward
out = walk_forward(MovingAverageCrossover, data, [{"short_window": 10, "long_window": 50}, …],
                   train_bars=400, test_bars=150, holdout_bars=150)
out["folds"][0]["training_start"], out["folds"][0]["training_evaluated_from"], out["folds"][0]["chosen"]
```

**Trade chiusi minimi.** `walk_forward(..., min_round_trips=N)` (intero 0–500, solo parola chiave,
0 = spento): in ogni fold le combinazioni con meno di N trade chiusi sul training hanno `excluded: true` e
`excluded_reason` («excluded: 2 closed trades»), restano nell'elenco `training` con il loro punteggio e non
possono essere scelte; vince la migliore delle altre (a parità la prima). Se in un fold nessuna combinazione
raggiunge N, si ferma tutto il walk-forward con `NotEnoughTrades` («No combination has at least N closed trades in the training», un `ValueError`; nessun test viene calcolato). Ogni riga di training ha `round_trips`
nelle metriche e `sample_warning` (meno di 30 trade chiusi, soglia fissa a prescindere da N). La soglia conta
solo i trade del training: i dati del test non entrano mai nella scelta. Con N = 0 scelte, punteggi e ordine
sono quelli di prima; le sole chiavi in più sono `round_trips` e `sample_warning`. `optimization.grid_search` e
`genetic_search` hanno la stessa opzione (nella griglia le escluse vanno in fondo alla lista; nel genetico
valgono −∞ nella selezione). Il walk-forward non ha un endpoint né una pagina: le opzioni valgono nella
libreria.

**Scegliere anche la strategia.** I candidati di `walk_forward` e `holdout_validation` possono avere
la chiave `"strategy"` (nome registrato: `moving_average_crossover`, `rsi_macd_fuzzy`, `volatility_breakout`); il primo argomento
`strategy_cls` può essere `None` (allora vale la strategia dei parametri di base). Un candidato con
`"strategy"` usa i parametri predefiniti di quella strategia più i campi comuni dei parametri di base (capitale,
costi, esecuzione, quota, uscite): i parametri specifici della richiesta non si applicano ai candidati. Il
riscaldamento è il più lungo tra le strategie, il test non partecipa alla scelta e a parità vince il primo
dell'elenco. Solo se almeno un candidato ha `"strategy"`: ogni fold del walk-forward ha `chosen_strategy` e la
risposta `strategy_counts` (fold vinti da ciascuna), `candidates_count` e `selection_note`; l'holdout ha
`chosen_strategy`, `strategy_counts` (la scelta vale 1) e `selection_note` («More candidates make the training score more optimistic: only the test counts»). Un candidato con un campo comune o sconosciuto insieme a `"strategy"`, o un campo sconosciuto senza, è un
`ValueError`. Senza la chiave l'output è quello di prima.

**Correzione del vincitore con Empirical Bayes.** Scegliere il migliore tra molti candidati
gonfia il risultato: il vincitore è spesso solo il più fortunato. `select="eb"` (solo parola chiave, in
`optimization.grid_search`, `optimization.genetic_search`, `research.walk_forward` e
`research.holdout_validation`; predefinito `"score"` = la scelta di sempre) sceglie invece il rendimento
medio per trade corretto. `research.eb_shrink(stime, errori_standard)` (solo numpy) calcola
`m` = media pesata con pesi 1/s², `τ²` = max(0, var(x) − media(s²)) con la varianza a ddof=0 e
`x̂ᵢ = m + τ²/(τ² + sᵢ²) · (xᵢ − m)`; con τ² = 0 tutti valgono m. Le stime sono, per ogni candidato, la media
dei rendimenti netti dei trade chiusi del **training** (in punti percentuali, al netto delle commissioni) e
l'errore standard s/√n con la deviazione per trade a ddof=1. Restano fuori dal gruppo i candidati con meno di
2 trade chiusi o deviazione 0 (`eb: null`, non sceglibili), quelli esclusi da `min_round_trips` e quelli che
non hanno un punteggio valido. Senza nessun candidato nel gruppo l'errore dice la causa (N = max(soglia, 2)):
`NotEnoughTrades` se i trade chiusi sono troppo pochi («No combination has at least N closed trades in the
training»), `NoTradeSpread` se i trade bastano ma gli errori standard sono circa 0 («select=eb cannot correct
any combination: … standard error about 0»). Con `eb` la scelta segue il rendimento medio per
trade, **non** lo Sharpe né il punteggio di Jesse (che restano nelle righe); `usable`, `degraded` e il resto
sono calcolati come sempre sul candidato scelto. Ogni riga ha `eb` (`raw_pct`, `std_error_pct`, `shrunk_pct`,
`reduction_pct` = grezzo − corretto, `n`); `walk_forward` ha il blocco `eb` in ogni fold e `select` nella
risposta, `holdout_validation` li ha nella risposta con `chosen_reason` = `"eb_best"` o
`"eb_tie_first_by_order"`. Il blocco `eb` riporta `m_pct`, `tau2`, `pool`, grezzo, corretto e riduzione dello
scelto e `test_avg_trade_pct`, il rendimento medio per trade nel test (mai usato nella scelta). Nel genetico la
correzione ha bisogno di tutti i candidati e non può essere la fitness: la ricerca resta quella di sempre
(stesso punteggio) e `select="eb"` sceglie, tra tutte le combinazioni valide valutate, quella col valore
corretto più alto. **Cautela:** i candidati vicini (SMA 20/50 e 20/60) sono correlati, quindi la correzione è
un'indicazione, non è esatta (`EB_NOTE`). La pagina dice «τ²=0: all the candidates in the group coincide after the correction, so the first in order was chosen.» solo quando τ² è davvero 0 (non a ogni `eb_tie_first_by_order`), e con riduzione negativa (grezzo sotto la media, la correzione lo alza) lo scrive al posto di «riduzione». Un errore standard di solo rumore di float (sotto 1e-9·max(1, |media|)) vale 0: il candidato resta fuori dal gruppo.

Altri tre studi in `strategy/research.py`, anche come endpoint (sotto):

- `holdout_validation`: un solo taglio training/test (70/30 di norma), scelta dei
  parametri solo sul training e verifica sul test con parametri congelati. L'obiettivo
  predefinito è il punteggio di ottimizzazione di [Jesse](https://github.com/jesse-ai/jesse) (MIT),
  riscritto da zero (`jesse_score`): `min(log10(trade) / log10(optimal_trades), 1)` × rapporto
  normalizzato, 0,0001 con 5 trade o meno o con rapporto ≤ 0 (Jesse scarta solo il negativo: qui
  anche lo 0, perché lo Sharpe arriva arrotondato). Tutti i candidati sono valutati sul training
  dalla barra in cui è pronto quello con il riscaldamento più lungo (`training_evaluated_from`),
  così le medie lunghe non pagano barre piatte. Ogni candidato ha `usable`: con "jesse" punteggio
  sopra il minimo, con "sharpe" Sharpe di training > 0, con "total_return" rendimento > 0 con almeno
  un trade chiuso. Se nessuno lo è, `usable` del risultato è falso: la scelta c'è ma non va usata
  (a parità vince il primo per ordine, `chosen_reason = "first_by_order"`). `degraded` è vero, con il
  motivo in `degrade_reason`, in quattro casi: Sharpe di training ≤ 0 (`training_not_positive`: la
  scelta era già debole), Sharpe di test non disponibile (`test_not_available`), test ≤ 0 con
  training positivo (`sign_change`), test sotto `degrade_threshold` (0,5) × training
  (`below_threshold`). **Rilanciarla cambiando i candidati dopo aver visto il test equivale a
  scegliere sul test**: per una verifica onesta usa `walk_forward` con il periodo finale riservato
  (`holdout_bars`), valutato una volta sola.
  Con `method="genetic"` i candidati non si elencano: la ricerca genetica di
  `optimization.genetic_search` sceglie solo sul training nello spazio min–max di `short_windows` e
  `long_windows` (ristretto alle coppie che possono avere corta < lunga), con 16 individui × 10
  generazioni e seme fisso (`seed`), quindi al massimo 176 valutazioni; a parità di punteggio vince la
  prima combinazione valutata. La risposta ha il blocco `genetic` (seme, popolazione, generazioni,
  elite, torneo, mutazione, `space`, `history` con il miglior punteggio per generazione,
  `evaluations`, `valid`, `shown`), `candidates` con le prime 20 righe (la scelta in testa) e
  `candidates_count` = `valid`; con la griglia `method` è `"grid"` e `genetic` è `null`.
  Con `min_round_trips=N` (0–500, 0 = spento) le righe con meno di N trade chiusi sul training sono
  `excluded` (con `excluded_reason`), restano in `candidates`, non si possono scegliere e non contano per
  `usable_candidates` né per `chosen_reason`; la risposta riporta `min_round_trips` solo se è > 0, e se
  nessuna riga la raggiunge è un errore (`ValueError` «No combination has at least N closed trades in the
  training», 422 nell'API). Ogni riga ha `sample_warning` (meno di 30 trade chiusi sul training).
  Con `strategies=moving_average_crossover,rsi_macd_fuzzy` (da 1 a 4 nomi registrati, senza
  ripetizioni, solo con `method=grid`: con la genetica 422; un nome sconosciuto è un 422 «strategies must be one of […]») i candidati sono, nell'ordine dei nomi, le coppie
  di medie mobili di sempre e per ogni altra strategia una combinazione con i parametri predefiniti (al
  massimo 40 in tutto); in questo caso la richiesta non è più limitata alle medie mobili: `strategy` e i suoi
  parametri danno solo i campi comuni. Vedi sopra per `chosen_strategy` e `strategy_counts`.
- `monte_carlo`: rimescola (`shuffle`) o ricampiona (`bootstrap`) i trade chiusi della
  tabella `round_trips` e dà i percentili 5/25/50/75/95 di rendimento finale e drawdown. Con
  `shuffle` il rendimento finale non cambia (cambia solo il drawdown). Il drawdown è sull'equity a
  fine trade: sottostima quello per barra, quindi va confrontato con `actual`, non con
  `max_drawdown_pct`. Con `position_size_pct` < 100 passa `exposure=position_size_pct / 100`.
  Al massimo 10 000 scenari e n · trade ≤ 20 milioni; seme in [0, 2³²). Con `bands=True` dà anche
  le bande per il grafico a ventaglio: `{"step": [0…K], "p5", "p25", "p50", "p75", "p95", "actual"}`
  in % dal capitale, con lo step j = equity dopo il j-esimo trade chiuso (0 = capitale iniziale) e
  `actual` il percorso reale; al massimo 200 step (primo e ultimo compresi), solo se
  n · (K + 1) ≤ 2 000 000, altrimenti `bands` è `null` e `bands_note` dice perché. Le bande non
  cambiano gli altri numeri (stesso seme, stessi percentili). Sull'asse dei tempi: con
  `execution="next_open"` lo step j cade sulla `exit_time` del j-esimo trade chiuso (lì
  `actual[j]` è l'equity del backtest); con `execution="close"` l'equity del backtest paga l'uscita
  sulla barra **dopo** `exit_time`, quindi lo step j va messo su quella barra.
- `signal_study`: rendimento a 1, 5 e 20 barre dopo ogni ingresso (segnale da 0 a 1
  tra due barre dopo il riscaldamento: un segnale già a 1 sulla prima barra valida non conta),
  dal close del segnale o dall'open successivo, confrontato con la stessa misura su tutte le barre
  (baseline). Misura la qualità del segnale, non un rendimento ottenibile: niente costi né uscite.
  Close non finiti o ≤ 0 dopo il riscaldamento danno errore, come nel backtest.

```python
from strategy.research import holdout_validation, monte_carlo, signal_study
holdout_validation(MovingAverageCrossover, data, candidati, train_frac=0.7, optimal_trades=30)
res = MovingAverageCrossover(params).backtest(data)
monte_carlo(res.round_trips, n=1000, seed=12345, method="shuffle", exposure=params.position_size_pct / 100,
            bands=True)
signal_study(MovingAverageCrossover(params), data, horizons=(1, 5, 20), entry="next_open")
```

Gli stessi studi sono endpoint, con i parametri del backtest (`symbol`, `period`, `interval`,
finestre, costi, `execution`, `position_size_pct`, stop…; predefiniti del bot) più le opzioni dello
studio, e solo con il motore vettorizzato:

| Endpoint | Opzioni (predefinito) | Limiti |
|---|---|---|
| `GET /api/backtest/holdout` | `train_frac` (0,7), `objective` (`jesse`, `sharpe`, `total_return`), `degrade_threshold` (0,5), `short_windows` (5,10,20,30,50), `long_windows` (50,100,150,200), `method` (`grid` o `genetic`), `seed` (12345, solo con `genetic`), `min_round_trips` (0, spento: trade chiusi minimi nel training per poter essere scelti), `strategies` (nomi separati da virgole, da 1 a 4, solo con `grid`), `select` (`score` o `eb`, `score`: con `eb` vince il rendimento medio per trade corretto con Empirical Bayes, solo sul training) | `min_round_trips` 0–500; `strategies` al massimo 4 nomi registrati e 40 candidati in tutto; `train_frac` 0,5–0,9; con `grid` candidati = coppie con corta < lunga, da 1 a 40; con `genetic` le liste danno gli intervalli (serve corta minima < lunga massima), al massimo 176 valutazioni, `seed` 0–4294967295 |
| `GET /api/backtest/monte-carlo` | `n` (1000), `seed` (12345), `method` (`shuffle` o `bootstrap`), `bands` (true) | `n` 1–2000; bande se n · (trade + 1) ≤ 2 000 000; `exposure` = `position_size_pct` / 100 |
| `GET /api/backtest/signal-study` | `horizons` (1,5,20), `entry` (= `execution`) | al massimo 5 orizzonti, ognuno ≤ 250 |
| `GET /api/backtest/grid` | `short_windows` (5,10,20,30,50), `long_windows` (50,100,150,200), `metric` (`sharpe`, `total_return`, `cagr`, `max_drawdown`) | celle = coppie con corta < lunga, da 1 a 400; al massimo 40 con stop o quota diversa da 100 |
| `GET /api/backtest/multi` | `symbols` (obbligatorio, es. `SPY,QQQ,BTC-USD`) | da 1 a 6 simboli, senza ripetizioni; ognuno da 1 a 20 caratteri tra lettere, cifre e `^ = . -` (come i nomi degli snapshot) |

```bash
curl "http://localhost:10000/api/backtest/holdout?symbol=SPY&period=5y&objective=sharpe&short_windows=5,20&long_windows=50,100"
curl "http://localhost:10000/api/backtest/holdout?symbol=SPY&period=5y&method=genetic&seed=7&short_windows=5,50&long_windows=60,200"
curl "http://localhost:10000/api/backtest/monte-carlo?symbol=SPY&period=5y&n=500&method=bootstrap"
curl "http://localhost:10000/api/backtest/signal-study?symbol=SPY&period=5y&horizons=1,5,20"
curl "http://localhost:10000/api/backtest/grid?symbol=SPY&period=5y&short_windows=5,10,20&long_windows=50,100&metric=sharpe"
curl "http://localhost:10000/api/backtest/multi?symbols=SPY,QQQ,BTC-USD&period=5y&short_window=20&long_window=50"
```

La risposta è il risultato della funzione di `research.py` (solo tipi JSON: valori non finiti come
`null`) più `symbol`, `interval`, `period` e `data_source`; l'holdout ha anche `candidates_count` (con
`method=genetic` le combinazioni valide valutate) e la nota «rilanciarlo dopo aver visto il test
equivale a scegliere sul test». Lo studio del segnale ha anche `confusion` (tabella 2×2 per orizzonte, con
la soglia presa da `fee_bps`). Nello studio del segnale la
lista `events` ha al massimo gli ultimi 500 eventi (`events_total` li conta tutti, `events_truncated`
dice se è tagliata; le statistiche per orizzonte usano sempre tutti): così la risposta resta sotto i
65 KB anche con 5 orizzonti. Un'opzione non valida dà 422 con lo stesso messaggio del sito senza
server (valore ricevuto ripetuto al massimo per 40 caratteri; oltre 300 caratteri il valore è
rifiutato prima di convertirlo). Danno 422 anche un parametro ripetuto con valori diversi
(`horizons=1&horizons=7`) e uno sconosciuto che somiglia a un parametro noto, con il suggerimento
(`horizon` → «forse 'horizons'?»); gli altri parametri sconosciuti si ignorano, come in
`/api/backtest`, e così le opzioni degli altri studi. Sono endpoint pubblici e pesanti per la VM da 1 GB:
oltre ai limiti gira **uno studio alla volta**; mentre uno è in corso gli altri ricevono **503
«Studio occupato»** con `Retry-After: 5` (il backtest normale non aspetta). Nel sito su GitHub Pages
gli stessi studi girano nel browser con `web/studies.py` (`holdout`, `monte_carlo`, `signal_study`,
stessi argomenti di `static_api.backtest`): stesso JSON byte per byte dell'API sui dati mock
(`tests/test_studies_api.py`), controllato anche in Pyodide 314.0.8 (numpy 2.4.6, pandas 3.0.2).

**Griglia in campione.** `/api/backtest/grid` calcola con
`sma_grid_vectorized` (a blocchi di al massimo 1 000 000 di elementi coppie × barre, per la VM da
1 GB) tutte le coppie corta < lunga e restituisce una cella per coppia (rendimento, CAGR, Sharpe,
drawdown, trade, `round_trips`, `sample_warning` (meno di 30 trade chiusi: badge «small sample») e `value` = la metrica scelta), la migliore (`best`), il Buy & Hold dello stesso
periodo e capitale e la nota «scelta in campione: verificala in "Training e test"»: la cella migliore
è scelta guardando tutti i dati, quindi va verificata con l'holdout o il walk-forward. Tutte le celle
partono dallo stesso inizio (`start`, fine del riscaldamento della finestra lunga più grande): una
cella coincide con `/api/backtest` delle stesse finestre quando la sua lunga è la più grande della
griglia, altrimenti con il backtest dallo stesso `start`. Oltre 400 celle: 422. Con quota investita
diversa da 100% o con stop, take profit o trailing ogni cella è un backtest a sé: al massimo 40 celle
e 800 000 celle × barre, altrimenti 422. Una finestra lunga che lascerebbe meno di 30 barre valutate
non entra nel calcolo (le sue celle sono `null`). Con `metric=max_drawdown` una cella senza trade
(drawdown 0) vince sempre: guarda anche `num_trades`. Stesse regole degli
studi (un calcolo alla volta, 503 con `Retry-After`, lettura pubblica) e stessa funzione nel sito
statico (`web.studies.grid`).

**Più simboli.** `/api/backtest/multi?symbols=SPY,QQQ` esegue lo stesso
backtest vettorizzato (stessi parametri, `symbol` non conta) su ogni simbolo: una riga per simbolo
con le metriche di `/api/backtest` per quel simbolo, il suo Buy & Hold (`buy_and_hold`, stesso
periodo, capitale e commissione d'ingresso) e `excess_return_pct`, più la riga `average` (media
semplice delle righe riuscite: ogni simbolo ha il suo periodo e i suoi dati, non è un portafoglio).
Una riga su serie simulata (`data_source` = `mock`, chiesta o di ripiego quando Yahoo non risponde, o
nel sito statico un simbolo senza snapshot) ha `data_warning: true` e resta fuori dalla media se
almeno un altro simbolo ha dati veri (`mock_count` le conta, `average.mock_excluded` dice quante ne
sono rimaste fuori); se sono tutte simulate, la media le usa tutte.
Un simbolo che fallisce (dati insufficienti, snapshot illeggibile, errore inatteso del calcolo o
della fonte) ha `error` e le altre chiavi `null`, e non ferma gli altri: per i dati insufficienti il
messaggio, per un errore inatteso solo il tipo e un testo generico (il dettaglio con il traceback è
nel log del server). Quando Yahoo non risponde e la fonte ripiega sulla serie simulata, invece, la
riga non ha `error`: ha `data_warning: true`, come sopra. Nel sito statico
`web.studies.multi(params, {simbolo: csv})` usa lo snapshot giornaliero di ogni simbolo (`data/<SIMBOLO>.csv`, di norma SPY, QQQ, AAPL, MSFT, BTC-USD
ed ETH-USD, `SNAPSHOT_SYMBOLS`) e la serie mock per gli altri o con candele non giornaliere;
`web.studies.multi_symbols(params)` dice quali snapshot caricare. Sul server i dati dei simboli si
scaricano dentro la coda degli studi: finché arrivano tutti (fino a 6 richieste a Yahoo) gli altri
studi ricevono 503.

#### Calcoli in background

Gli studi più pesanti (e anche il backtest) si possono lanciare in background, con stato e
annullamento (`web/jobs.py`). `kind` e parametri stanno nella query, gli stessi
della GET corrispondente: stessa validazione, stessi testi d'errore e risultato identico al JSON
della GET.

```bash
curl -X POST 'localhost:10000/api/jobs?kind=holdout&symbol=SPY&period=2y'   # 202 {"id", "status_url", …}
curl localhost:10000/api/jobs/<id>            # queued → running → done (o failed / cancelled), "result"
curl -X POST localhost:10000/api/jobs/<id>/cancel
curl localhost:10000/api/jobs/stats           # acceso?, runner, in corso, in coda (nessun id)
```

`kind` = `backtest`, `costs`, `holdout`, `monte-carlo`, `signal-study`, `grid`, `multi`. Il calcolo
gira in un processo figlio (`python -m web.job_worker`, con `nice 10` e un solo thread BLAS), uno alla
volta, sullo stesso «posto» degli studi GET: mentre un lavoro è in corso o aspetta il posto, le GET
degli studi rispondono 503 come prima. Durante il calcolo l'annullamento ferma il figlio (SIGTERM, poi
SIGKILL dopo 2 s) e il bot, nello stesso processo dell'API, continua a girare. Il download dei dati
invece non si interrompe: un annullamento chiesto in quel momento risponde subito con
`status: "running"` e il lavoro diventa `cancelled` appena il download finisce, senza calcolo; il client
deve quindi continuare a interrogare `/api/jobs/<id>` finché lo stato non è finale. Limiti: gli stessi delle GET
per i parametri, al massimo 3 lavori in attesa (503 oltre), scadenza di 120 s (504; si conta
dall'inizio del download ma ferma solo il calcolo: un download lento finisce comunque, poi 504), un lavoro che
nessuno interroga per 120 s si annulla (410). Un risultato resta disponibile fino a 10 minuti, ma solo
finché è fra gli ultimi 5 lavori finiti (`KEEP_FINISHED`): con molti lavori uno più vecchio sparisce
prima (404), quindi conviene leggerlo appena è `done`. Tutto si perde a ogni riavvio. L'id (22 caratteri) vale da chiave del lavoro: non esiste un
elenco dei lavori e nei log, che sono pubblici, c'è solo il suo prefisso di 6 caratteri. Con il
runner `thread` (sviluppo) l'annullamento durante il calcolo scarta il risultato ma non ferma la CPU.
Una griglia troppo lenta (quota diversa da 100 o stop, oltre 40 celle) si scopre solo con i dati caricati: la GET
risponde subito 422, il lavoro invece è accettato (202) e finisce `failed` con lo stesso 422 e lo stesso testo.
Il log d'accesso di uvicorn (stdout del container, non `/api/logs`) riporta i percorsi interi, quindi anche gli id
completi in `/api/jobs/<id>`: chi legge quei log può leggere o annullare i lavori finché esistono.

### App di riferimento analizzate con REA

`tools/analyze_apps.sh` usa [REA](https://github.com/morluto/REA) (MIT) sul tuo computer, con il
telefono collegato via adb: copia gli APK di TradingView, BTS, TradeTracer e Replay Trader fuori
dalla repo, ne legge manifest, librerie e stringhe, e `tools/app_report.py` scrive una scheda per
app in `docs/analyzed-apps/` (grafici, indicatori, notifiche, backtest
e replay). Nelle schede solo dichiarazioni e conteggi, niente codice copiato.

### Prova della dashboard nel browser

`tools/smoke_dashboard.sh` usa [agent-browser](https://github.com/vercel-labs/agent-browser)
(Apache-2.0): avvia l'app con dati mock, apre la dashboard a 1280×800 e 390×844, controlla
metriche, grafico e assenza di errori nella pagina, un backtest con quota investita 50% e stop
(motivi d'uscita, nota «Nel bot valgono solo se impostati…», BUY e SELL sulla stessa barra, «Opzioni avanzate»
aperte a 390 px senza scorrimento laterale), «Usa la configurazione del bot» con il server a
`POSITION_SIZE_PCT=50`, `STOP_LOSS_PCT=5` e `TAKE_PROFIT_PCT=10` (gli stop del bot entrano nel modulo), prova Avvia/Ferma senza chiave (401) e con chiave, salva gli screenshot.
Controlla anche il grafico dei prezzi (una candela per barra, tempi crescenti, un segno per
ordine, drawdown, logo di TradingView, clic su una riga dei trade che porta il grafico su quel tratto),
un backtest col motore a eventi uguale a `/api/backtest?…&engine=events&trade_quantity=3` (nel sito
senza server uguale al Python locale) e Subresource Integrity: i due script del CDN hanno `integrity`,
`crossorigin` e `defer`, e una copia alterata di Lightweight Charts o di Chart.js viene rifiutata dal
browser (per Chart.js la pagina dice che il grafico dell'equity non c'è). Senza rete
verso il CDN: `CHARTJS_FILE=…/chart.umd.js` e `LWC_FILE=…/lightweight-charts.standalone.production.js`
(da `npm pack chart.js@4.4.1` e `npm pack lightweight-charts@5.3.0`), che la pagina carica con lo
stesso `integrity` dei suoi tag (il browser verifica l'hash), oppure `ALLOW_NO_CHARTJS=1` e
`ALLOW_NO_LWC=1` per saltare quei controlli.
Entrambi provano anche lo storico dei backtest: a 1280 e a 390 px due backtest con SMA diverse, due
prove spuntate, confronto e grafico presenti, storico ancora lì dopo la riapertura e pagina che non scorre di lato.
Per finestra controlla anche i dati ripetibili (blocco comune `check_same_data`): «Rifai con gli stessi dati» e
«Rifai» dallo storico mandano `dataset=<impronta>` e danno le stesse metriche, un'impronta inventata dà il testo del 404
(con il server uguale a quello di `/api/backtest`) e «Rifai con i dati di oggi», e la qualità delle candele di SPY usa il
calendario NYSE/Nasdaq. Con il server gli studi passano dai calcoli in background: lo script conta le `POST /api/jobs` e
l'esito di ogni lavoro (prima contava i 503), annulla con un clic vero uno studio lungo (griglia con quota 50% su BTC-USD
5m, o holdout genetico se la griglia finisce prima) a 390 e 1280 px, controllando che la pagina non scorra di lato, che
«Annulla» si veda, che `/api/status` risponda in meno di 2 s e che «Esegui un ciclo» passi durante il calcolo, e che dopo
l'annullamento `/api/jobs/stats` non abbia calcoli in corso entro 5 s. Con `PAGES=1` controlla che la `POST /api/jobs`
da un'altra origine passi senza preflight e che il preflight con `X-API-Key` sia autorizzato. `tools/smoke_static.sh`
controlla in più che il sito non chieda mai `/api/jobs` e che `py/manifest.json` contenga `utils/market_calendar.py`.
Contro una dashboard pubblicata (`BASE_URL`) i controlli dei dati ripetibili richiedono un server con `dataset=`.
Inoltre (`check_rating_and_sizing`) i tre badge del consenso tecnico uguali a `/api/rating`, la pagina che non scorre di lato a
390 px, le 7 linee dei pivot classici con i prezzi di `/api/rating?symbol=SPY&timeframes=1d` e un backtest col rischio
fisso per trade uguale a `/api/backtest?…&sizer=volatility`; nel sito senza server (`check_rating_and_sizing_static`) 15m e 1h
«solo con il server», il giornaliero calcolato in Pyodide e i pivot uguali al Python locale.
Inoltre (`check_strategies`) il menu «Strategia» uguale a `/api/strategies` (con `PAGES=1` anche il CORS di quella GET),
un backtest RSI/MACD uguale a `/api/backtest?strategy=rsi_macd_fuzzy…`, training/test e griglia bloccati con RSI e il
Monte Carlo che risponde, la lente 5m (sul server mock la riga «Lente» col motivo dell'API), la riga «Uscite della
strategia» uguale a `/api/status`, lo storico con una prova RSI e una SMA confrontate; senza server
(`check_strategies_static`) il catalogo da Pyodide uguale a `static_api.strategies()`, il backtest RSI in pandas 3 uguale
al Python locale, la lente col motivo del Python locale e uno `status.json` con il solo stato delle uscite in
`last_signal` (nessun errore, «Ultimo segnale» vuoto).
`tools/smoke_static.sh` fa lo stesso sul sito senza server, con il bot a `POSITION_SIZE_PCT=50`. Con `PAGES=1` serve la pagina come la pubblica
`pages.yml` (con `config.js`) da un'altra origine e controlla anche CORS: origine della
dashboard autorizzata, preflight di `X-API-Key`, origine estranea rifiutata. Con
`BASE_URL=https://lorenzomp7.github.io/QuantTradingSystem/ API_KEY=…` prova la dashboard
pubblicata contro l'API indicata dal suo `config.js` (o da `API_URL`) senza cambiare lo
stato del bot: Avvia si prova solo se è già acceso, Ferma mai; `ALLOW_CONTROL=1` dà il
consenso ad avviarlo e fermarlo. In CI gira come job facoltativo `smoke-dashboard`,
nelle due modalità. (The static-site check `tools/smoke_static.sh` is not part of it any more: it runs as the
blocking CI job `smoke-static`.)

La chiave API inserita nella dashboard resta solo nella scheda (`sessionStorage`):
l'origine `lorenzomp7.github.io` è condivisa da tutte le pagine GitHub Pages dell'account,
che con `localStorage` potrebbero leggerla. Per lo stesso motivo CORS autorizza l'intera
origine, non il solo progetto: un dominio dedicato per Pages la renderebbe separata.

```bash
npm i -g agent-browser && agent-browser install --with-deps
bash tools/smoke_dashboard.sh          # 0 = tutto ok, 1 = primo controllo fallito
```

---

## Fase 3 — Istruzioni di deploy

### 1. GitHub

Crea un repository **vuoto** su GitHub (senza README/.gitignore) chiamato
`QuantTradingSystem`, poi dalla cartella del progetto:

```bash
cd QuantTradingSystem
git init
git add .
git commit -m "Initial commit: QuantTradingSystem"
git branch -M main
git remote add origin https://github.com/<TUO-UTENTE>/QuantTradingSystem.git
git push -u origin main
```

Verifica prima del push che `.env` **non** compaia in `git status`
(è escluso da `.gitignore`).

### 2a. Deploy gratuito senza server: GitHub Pages + GitHub Actions

È la modalità attiva finché nel repo non ci sono le variabili `USE_VM` (= `true`) o `API_HOST`.
Costo: 0 € (repo pubblico: minuti di Actions e Pages gratuiti).

CI and supply chain for this mode:

- `pages.yml` installs `requirements-lock.txt` with `pip install --require-hashes` (hash-pinned, PyPI only,
  Python 3.12 / Linux). Regenerate it after changing `requirements.txt`:
  `pip-compile --generate-hashes --strip-extras --output-file=requirements-lock.txt requirements-lock.in`.
  The CI job `lock` repeats that install, and `.github/dependabot.yml` proposes one monthly update PR.
- The Pyodide version is set only by `PYODIDE_URL` in `tools/build_static_site.py`. The CI job
  `pytest-pandas-pyodide` runs `tests/test_static_site.py` with the numpy/pandas versions of that Pyodide
  release (read from its `pyodide-lock.json`), because the server uses pandas 2 while Pyodide ships pandas 3.
- `.github/workflows/secrets.yml` runs `scripts/check_secrets.py` on every push and pull request: it fails if
  a tracked file looks like it holds a key or token (values are never printed; known placeholders are listed in
  `ECCEZIONI`). It always scans from the repository root, decodes UTF-16 files, and checks GitHub (`ghp_`, `gho_`, `ghu_`, `ghs_`,
  `ghr_`, `github_pat_`), Anthropic, OpenAI, OpenRouter, xAI and Google keys, private keys and literal
  `CONTROL_API_KEY` / `X-API-Key` values. Accepted limits (non-strict xfail tests in `tests/test_check_secrets_edge.py`):
  secrets inside base64 or otherwise encoded lines, no per-line exceptions (only per file, kind and exact line), and
  `CONTROL_API_KEY` values shorter than 12 characters.
  Keep GitHub secret scanning and push protection enabled in Settings → Code security.

- **Bot** → ogni ora (minuto 17) il workflow `pages.yml` esegue un ciclo (`tools/bot_once.py`,
  broker paper, `BTC-USD` a candele 1h su 60 giorni). Conto, log e storia dell'equity
  restano nel branch `bot-state` (un solo commit, riscritto a ogni esecuzione): `broker.json`
  (stato completo del paper broker), `status.json` (come `/api/status`, più `mode`, `cycles`,
  `last_rejection`, `broker_saved` e `blocked_cycles`), `logs.json` ed `equity.csv`. In
  `last_signal.signal_key` c'è la candela già valutata: l'esecuzione dopo, se la candela chiusa è la
  stessa, riusa il segnale. Nel conto (`account`, anche in `/api/status`) il `pnl` si
  divide in `realized_pnl` (trade chiusi, al netto delle commissioni) e `unrealized_pnl` (posizione
  aperta al prezzo corrente meno il suo costo, commissione d'acquisto compresa), con la regola del
  costo medio di `execution/reconcile.py`: la somma è uguale al `pnl` entro un centesimo, perché
  ognuno dei tre è arrotondato a sé (per ora senza grafico né totali per mese).
  `last_rejection` è (lato, quantità, cassa, prezzo, `fee_bps`, `slippage_bps`) dell'ultimo BUY
  rifiutato: lo stesso BUY si riprova solo se cassa o quantità cambiano o se il prezzo o un costo
  scendono (una memoria salvata da una versione precedente, più corta, fa riprovare una volta).
  `broker_saved` è `false`
  quando lo stato prodotto dal ciclo non si ricaricherebbe: allora `broker.json` resta quello di
  prima, `account` in `status.json` è il conto rimasto su disco, l'ordine del ciclo (eseguito
  solo in memoria) compare in `last_signal.skipped` come non salvato, e la run esce con 1.
- **Dashboard** → <https://lorenzomp7.github.io/QuantTradingSystem/>: stato e log dai file del
  bot; backtest e tabella dei costi calcolati nel browser con [Pyodide](https://pyodide.org)
  dallo stesso codice Python dell'API, sui prezzi giornalieri di Yahoo aggiornati una volta al
  giorno (`tools/data_snapshot.py`, tutta la storia per SPY, QQQ, AAPL, MSFT, BTC-USD, ETH-USD). La prima
  apertura scarica circa 20 MB (Python, NumPy, pandas), poi il browser li tiene in cache. Intanto la pagina dice il
  passo: «1 of 3 Downloading Python», «2 of 3 Loading the packages», «3 of 3 Computing».

Attivazione, una volta sola:

1. Unisci il lavoro su `main`: le esecuzioni pianificate partono solo dal branch predefinito.
2. **Settings → Pages → Source: GitHub Actions**.
3. **Actions → GitHub Pages → Run workflow**: primo ciclo e prima pubblicazione.

| Variabile del repo (facoltativa) | Default | Effetto |
|---|---|---|
| `BOT_ENABLED` | `true` | `false` = cicli saltati, la pagina resta |
| `BOT_SYMBOL` | `BTC-USD` | simbolo del bot |
| `SNAPSHOT_SYMBOLS` | `SPY,QQQ,AAPL,MSFT,BTC-USD,ETH-USD` | simboli con i prezzi per il backtest; gli altri usano la serie mock |

Limiti rispetto alla VM: un ciclo all'ora invece che al minuto, e GitHub può ritardare o saltare
un'esecuzione pianificata; dopo 60 giorni senza commit sul repo GitHub sospende le esecuzioni
pianificate (si riattivano da Actions). Niente pulsanti Avvia/Ferma: si usa `BOT_ENABLED` o
*Run workflow*. Per ripartire con un conto nuovo cancella il branch `bot-state`.
Avvisi: un ciclo fallito rende rossa l'esecuzione (GitHub manda la notifica), gli ordini sospesi
per dati mock o vecchi compaiono come avviso nella run, e la pagina mostra «IN RITARDO» se lo
stato ha più di 3 ore. Ordini sospesi a lungo: `blocked_cycles` conta i cicli di fila
con ordini sospesi, per dati mock, vecchi o insufficienti (non conta il blocco della qualità delle candele, che
ferma solo i nuovi BUY e lascia passare le uscite: il motivo resta in `orders_blocked`; resta com'è con
`BOT_ENABLED=false` o con
un ciclo fallito, torna a 0 al primo ciclo valido; un valore rovinato riparte da 0 con un avviso).
Al sesto ciclo di fila (6 ore) `tools/bot_once.py` salva lo stato, scrive un errore `::error::` ed
esce con il codice 3: l'esecuzione diventa rossa e GitHub manda l'e-mail. Poi la run torna rossa
una volta ogni 24 cicli (una al giorno), mentre negli altri cicli ancora sospesi c'è solo un avviso
`::warning::`. I log del ciclo sono scritti con i comandi di GitHub Actions spenti
(`::stop-commands::`), così nessun testo nei log diventa un'annotazione. Il passo finale «Esito del
bot» parla però di «ciclo fallito» anche con il codice 3: il motivo vero è nell'errore del passo
«Ciclo del bot» e in «Stato del bot» nella pagina.

Runbook «ordini sospesi da N cicli»:
1. **Significa** che da N ore il bot non invia ordini: il motivo è in «Ordini sospesi» nella pagina
   (`status.json`, `data.orders_blocked`).
2. **Controlla** `python -m utils.data_health` (Yahoo raggiungibile e dati recenti?) e, se il motivo è
   «dati insufficienti», `DATA_PERIOD` rispetto a `LONG_WINDOW` (servono `bars_needed` candele chiuse:
   `LONG_WINDOW` per l'incrocio di medie; il valore è in `/api/data-health`).
3. **Sblocca**: si sblocca da solo al primo ciclo con dati validi (*Run workflow* per non aspettare
   l'ora); se Yahoo resta bloccato per giorni, `BOT_ENABLED=false` ferma cicli e avvisi.

Protezioni (`RISK_*`, vedi «Dati: provenienza e blocco degli ordini»): il loro stato (picco, pausa,
stop scattato) passa da una run all'altra in `status.json` → `risk_state`, scritto solo con le
protezioni accese e solo insieme a `broker.json` (se il conto non si salva resta quello di prima).
Un `risk_state` illeggibile o alterato **non ferma il bot**: le protezioni ripartono da zero (picco
dall'equity attuale, nessuna pausa, nessuno stop in corso), con un `::warning::` nella run e un
avviso nei log. Cambiare `RISK_COOLDOWN_BARS` accorcia una pausa in corso alla nuova durata; spegnere
una protezione ne cancella lo stato. Una pausa non è un ciclo sospeso: `blocked_cycles` resta 0. Il
primo stop del bot aggiunge a `equity.csv` la colonna `order_reason` in fondo (`risk_stop_loss` sulla
riga dello stop, vuota sulle altre, comprese quelle di prima): con le protezioni spente il file resta
con le colonne di sempre. Un `equity.csv` illeggibile (codifica sbagliata, CSV rovinato) non rende rossa
la run: conto e stato sono già salvati, la riga di quella run non si scrive e c'è un `::warning::`.

Uno stato salvato illeggibile o alterato non viene mai sostituito da un
conto nuovo: il ciclo si ferma con l'errore in pagina. Solo `main` aggiorna il conto: *Run
workflow* da un altro branch ricostruisce la pagina senza toccare `bot-state`.
Prova in locale: `PYODIDE_DIR=… bash tools/smoke_static.sh` (vedi l'intestazione dello script).

### 2b. Deploy gratuito con VM: GitHub Pages + VM Oracle

- **Dashboard** → GitHub Pages, <https://lorenzomp7.github.io/QuantTradingSystem/> (workflow `pages.yml`).
- **API + bot** → container Docker su una VM Oracle Cloud *Always Free* condivisa con gli altri progetti,
  dietro Caddy con HTTPS automatico (workflow `deploy-backend.yml`). La VM non va mai in sleep: niente keep-alive.
  The five workflows (`deploy-backend.yml`, `sentinel.yml`, `sentinel-guard.yml`, `render-keys.yml`,
  `render-relay.yml`) call the common workflows of GateVM at a pinned commit SHA: steps and their tests are in GateVM;
  the data health check stays here, as the job `health` of `deploy-backend.yml`. Test of the callers: `tests/test_workflow_gatevm.py`.

1. Crea la VM una volta sola seguendo [deploy/README.md](deploy/README.md).
2. In **Settings → Secrets and variables → Actions** del repo:

   | Tipo | Nome | Valore |
   |---|---|---|
   | Secret | `VM_HOST` | IP pubblico della VM (secret e non variabile: GitHub lo nasconde nei log) |
   | Secret | `VM_SSH_KEY` | chiave privata di deploy **solo di questo progetto**: passa dal cancello della VM (repo GateVM), che le lascia solo «check» e «deploy» di QuantTradingSystem; non è la chiave di amministrazione della VM (vedi [deploy/README.md](deploy/README.md)) |
   | Secret | `CONTROL_API_KEY` | chiave per start/stop/run-once, es. `openssl rand -hex 24` |
   | Variable | `SYMBOL`, `DATA_INTERVAL`, `DATA_PERIOD` | facoltative (di base `BTC-USD`, `5m`, `5d`) |
   | Variable | `API_HOST` | facoltativa: dominio tuo per l'API |
   | Variable | `USE_VM` | (vecchio nome, ancora letto: `USA_VM`) `true` quando il deploy sulla VM risponde: la dashboard su Pages passa all'API sulla VM |
   | Variable | `CORS_ORIGINS` | facoltativa, di base `https://lorenzomp7.github.io` |

3. **Settings → Pages → Source: GitHub Actions**.
4. Da **Actions** lancia *Deploy backend* e poi *GitHub Pages* (*Run workflow*).
   L'API risponde su `https://quant.<IP con i trattini>.sslip.io` (Swagger su `/docs`) e la dashboard
   su Pages la usa in automatico; la dashboard resta disponibile anche all'indirizzo dell'API.
5. Nella dashboard inserisci `CONTROL_API_KEY` in alto a destra per avviare/fermare il bot.

Dai push successivi su `main` i due workflow si aggiornano da soli. Con `USE_VM` = `true`
`pages.yml` collega la pagina alla VM (indirizzo dal secret `VM_HOST`) e non esegue più il bot su Actions.

### 2c. Riserva su Render

`render.yaml` descrive un servizio Render Free (`QuantTradingSystem`, https://quanttradingsystem.onrender.com)
con la stessa API della VM e broker `paper`. Funziona come la riserva di BoatRadar:

- **Dashboard:** in modalità VM `config.js` elenca prima la VM e poi Render (`tools/config_pages.py`). Se la VM
  non risponde davvero (anche `/health` giù; senza rete sul telefono non cambia) la pagina passa da sola a Render
  (mentre Render si sveglia, fino a un minuto, lo dice in alto: «Sveglio Render…» compare solo finché Render non ha
  risposto, o se non risponde da 15 minuti e può essersi addormentato, non a ogni aggiornamento); da Render riprova
  la VM ogni 5 minuti, quando la riapri e appena Render la vede di nuovo su (al più una volta al minuto), e ci torna.
  Su Render la scheda Stato ha la riga «Staffetta»: bot su Render perché la VM non risponde; «riserva in attesa: la
  VM non risponde, il bot parte qui tra circa N minuti» (da `take_in_seconds`; «dopo pochi minuti» se manca) quando
  nemmeno Render vede la VM ma la staffetta non ha ancora preso il bot; «riserva in attesa: il bot è sulla VM» altrimenti. Sulla riserva in attesa «Esegui un ciclo» è
  disattivato e una riga dice perché (l'ordine finirebbe sul conto di Render mentre il bot è sulla VM). L'Account
  avvisa che il conto paper è quello di Render, separato da quello della VM.
- **Bot a staffetta** (`core/standby.py`): su Render il bot è spento all'avvio. Render controlla ogni minuto
  il `/health` della VM (`STANDBY_PRIMARY_URL`) e avvia il bot quando la VM non risponde da 3 minuti, lo ferma
  quando la VM risponde di nuovo da 2 minuti (al ritorno della VM i due bot girano insieme al più 2-3 minuti).
  Con la VM su, «Avvia» ed «Esegui un ciclo» (`/api/bot/run-once`, anche con `Idempotency-Key`) su Render
  rispondono 409 e un bot acceso lì si ferma al controllo dopo. Il conto paper di Render è suo. Se la VM gira ma
  il suo `/health` non si raggiunge (Caddy o certificato), Render la crede giù.
  `/health` di Render mostra `standby` = `{active, primary_ok}` (lo legge la sentinella); `/api/status` ha in più
  gli orari dei controlli come date ISO (`last_check_at`, `last_ok_at`, `fail_since_at`, `ok_since_at`) e sull'orologio
  monotono del processo (`*_mono`, secondi utili solo come differenze), `gate_skips`, `last_gate_at`, `manual_stop`, `probe_error` (solo il nome dell'errore, per esempio
  `TimeoutError`), `take_in_seconds` e `release_in_seconds`. Mai l'indirizzo della VM, né nello stato né nei log.
  L'archivio `STATE_DB_PATH` non va acceso su Render: il disco di Render Free è effimero e si azzera a ogni
  deploy o riavvio. Se su Render manca `STANDBY_PRIMARY_URL` (con `AUTO_START_BOT=false`) il log di avvio lo
  dice: il bot non partirebbe mai.
  `/health` riporta anche `commit` (i primi 12 caratteri del commit installato, letti una volta all'avvio dal file `REVISION` che il deploy scrive nella radice del pacchetto); la chiave manca se il file non c'è o non è valido, e il cancello di GateVM la confronta dopo il deploy.
- **Niente ordini doppi**: mentre il bot gira su Render, prima di ogni ordine (BUY, SELL e stop delle
  protezioni) Render sonda di nuovo la VM; se risponde l'ordine non parte e il ciclo lo scrive in `skipped`
  («VM attiva: ordini solo sulla VM»), senza sospendere gli ordini. Così nei 2 minuti fra il ritorno della VM e
  lo stop del bot su Render (o con una VM che va e viene) gli ordini restano sulla VM.
- **Stop a mano durante il guasto**: «Ferma» su Render con la VM giù ferma il bot e la staffetta non lo riavvia
  (`manual_stop` = true in `/api/status`) finché non premi «Avvia», la VM torna o Render si riavvia (per esempio a
  ogni push su `main`, che fa l'auto-deploy: lo stop a mano sta solo nella memoria del processo e al riavvio, con la
  VM ancora giù, la staffetta riprende il bot dopo 3 minuti); al guasto dopo la staffetta
  riparte normale. Un bot che muore da solo, invece, riparte al controllo successivo.
- **Limiti della staffetta**, da conoscere:
  - *rete divisa*: se Render non vede la VM ma la VM è viva (problema di rete fra i due, Caddy, certificato), il
    bot gira su tutti e due; la sonda prima di ogni ordine non lo evita, perché anche lei non vede la VM;
  - *due bot al ritorno della VM*: per 140-210 s (2 minuti di conferma più fino a un controllo e il tempo di
    avvio) girano due bot; Render non manda ordini finché la sua sonda vede la VM, ma le due valutazioni
    restano separate;
  - *ore di Render*: ogni push su `main` fa l'auto-deploy di Render, che sveglia il servizio e consuma ore delle
    750 mensili anche senza guasto; durante un guasto la sentinella lo tiene sveglio;
  - *solo broker paper*: con un broker reale questo schema farebbe **ordini doppi** (due conti che credono
    ognuno di essere il solo, rete divisa, ordini partiti mentre la sonda dava la VM giù). Non va usato così:
    servirebbe un lock condiviso fra i due server o un solo conto con ordini idempotenti.
- **L'IP della VM non è un vero segreto**: con la VM `config.js` della pagina contiene l'indirizzo sslip.io (che
  ha l'IP dentro) e i certificati HTTPS sono nei registri pubblici (Certificate Transparency). Si tiene fuori
  dalla repo e dai log per non regalarlo, ma le difese vere sono altre: SSH solo con chiavi, e la chiave di
  deploy che passa dal cancello di GateVM e può solo pubblicare questo progetto.
- **Sentinella** (`sentinel.yml`, con `sentinel-guard.yml` che la fa ripartire se la catena si rompe o resta bloccata in attesa):
  controlla la VM ogni 3 minuti e, se è giù, sveglia Render e lo tiene sveglio finché la VM non torna; apre una
  issue durante il guasto e la chiude dopo. È solo di questo progetto: non dipende da quella di BoatRadar.
  Its steps are in GateVM (common workflows, pinned SHA); here are the triggers and the values of this project.

Si crea una volta da Render → New → Blueprint → questa repo. Le variabili con segreti o con l'IP della VM non si
scrivono su Render a mano: *Chiavi su Render* (`render-keys.yml`) copia `CONTROL_API_KEY` dal secret di GitHub
e *Staffetta del bot su Render* (`render-relay.yml`) scrive `STANDBY_PRIMARY_URL` dal secret `VM_HOST`
(servono il secret `RENDER_API_KEY`, e id e nome del servizio nei due workflow). Costo: 0 € (Render Free, minuti
di Actions gratuiti per la repo pubblica); le 750 ore al mese di Render si consumano solo durante i guasti.

### Regole del bot in un file solo (`config/bot.json`)

Le scelte di trading del bot (titolo, strategia e parametri, costi, capitale, dimensionamento, protezioni `RISK_*`,
stop, filtro del consenso, `ENTRY_AFTER_NEW_CROSS`, `DATA_QUALITY_BLOCK`; 26 chiavi) si cambiano in
`config/bot.json`: un oggetto JSON piatto con gli **stessi nomi delle variabili d'ambiente** e i valori
predefiniti di oggi, quindi il bot non cambia finché non si modifica il file.

- **Ordine di lettura**: predefinito del codice → file → variabile d'ambiente, che vince. Una variabile vuota
  ricade sul file (eccezione come oggi: `SYMBOL`, `DATA_PERIOD`, `DATA_INTERVAL`, `ENTRY_AFTER_NEW_CROSS` e
  `DATA_QUALITY_BLOCK`, dove una variabile presente ma vuota vince).
- **Controlli all'avvio**: una chiave sconosciuta, un tipo sbagliato (`"SHORT_WINDOW": "20"`, `"DATA_QUALITY_BLOCK": "yes"`),
  `NaN`/`Infinity`, una chiave doppia o un JSON non valido fermano l'avvio con il nome della chiave. I limiti dei
  valori sono quelli di sempre (stessi messaggi); nel file si controlla solo il tipo.
- **`BOT_RULES_FILE`**: vuota = `config/bot.json`; un percorso relativo parte dalla cartella di `config.py`;
  `off` = nessun file (lo usano i test). Un percorso scelto che manca è un errore; il file predefinito assente
  vale «nessuna regola».
- **Solo ambiente** (non stanno nel file): `ENVIRONMENT`, `LOG_LEVEL`, `CONTROL_API_KEY`, `CORS_ORIGINS`,
  `DATA_SOURCE`, `AUTO_START_BOT`, `BROKER`, `ALPACA_*`, `CCXT_*`, `STATE_DB_PATH`, `DATASET_*`, `STANDBY_*`,
  `RENDER`, `JOBS_*`, `JOB_TIMEOUT_SECONDS`, `USE_VM`, `VM_HOST`, `BOT_ENABLED`, `BOT_SCHEDULE`, `BOT_SYMBOL`.
- **Dove si vede**: `/api/status["rules"]` (e `state/status.json` del bot) riporta il file, l'impronta SHA-256 dei suoi
  byte e, per ogni chiave, valore in uso e fonte (`predefinito`, `file`, `ambiente`). «Usa la configurazione del
  bot» della dashboard legge `/api/status["params"]`, che viene dalla stessa configurazione.
- **VM, Render e Actions**: finché `deploy/compose.yml`, i workflow e `render.yaml` impostano una variabile di
  trading, quella vince sul file (ambiente > file). Per far valere il file bisogna togliere quelle variabili da
  lì: non è ancora fatto (serve il via libera).

Non creare `config/__init__.py`: `import config` caricherebbe la cartella al posto di `config.py`.

### Variabili d'ambiente

| Variabile | Obbligatoria | Default | Descrizione |
|---|---|---|---|
| `CONTROL_API_KEY` | **sì (prod)** | — | Protegge start/stop/run-once. Senza, chiunque può controllare il bot |
| `CORS_ORIGINS` | no | `https://lorenzomp7.github.io` | Origini (separate da virgola) da cui il browser può chiamare l'API |
| `STANDBY_PRIMARY_URL` | no | — | Solo su Render: `/health` della VM per la staffetta del bot (con `AUTO_START_BOT=false`). Contiene l'IP: la scrive `render-relay.yml` |
| `STANDBY_CHECK_SECONDS` / `STANDBY_DOWN_SECONDS` / `STANDBY_UP_SECONDS` | no | `60` / `180` / `120` | Ogni quanto si controlla la VM, dopo quanto il bot parte su Render, dopo quanto si ferma |
| `RENDER` | no | — | La imposta Render (`true`): con `AUTO_START_BOT=false` e senza `STANDBY_PRIMARY_URL` l'avvio scrive un avviso |
| `BOT_MODE` / `APPROVAL_TTL_MINUTES` | no | `auto` / `10` | `auto` = ordini da soli; `approval` = BUY e vendite della strategia aspettano un tocco su Telegram. Scadenza dell'ordine in attesa, da 1 a 60 minuti (fuori limiti = errore all'avvio) |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | no | — | Bot e chat di Telegram per l'approvazione e le notifiche. Solo da variabili d'ambiente: mai nei file, nei log o nelle API |
| `DATA_SOURCE` | no | `yahoo` | `yahoo`, `mock` o `alpaca` (vedi «Alpaca come fonte dei dati» sotto la tabella); un valore diverso blocca l'avvio |
| `DATA_FALLBACK` | no | vuota | Solo con `DATA_SOURCE=alpaca`: `yahoo` = se Alpaca non risponde si usa Yahoo (ripiego dichiarato in `data`, gli ordini continuano); vuota = serie mock e ordini sospesi, come per Yahoo. Altri valori bloccano l'avvio |
| `ALPACA_API_KEY_ID` / `ALPACA_API_SECRET_KEY` | solo con `DATA_SOURCE=alpaca` | — | 🔐 **Segreti** per i **dati** di Alpaca: solo variabili d'ambiente, mai nel repo né in `Settings`. **Sono un'altra coppia** rispetto a `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` del broker (segnaposto) |
| `SYMBOL` | no | `BTC-USD` | Ticker da tradare (es. `ETH-USD`, `SPY`, `AAPL`) |
| `DATA_PERIOD` / `DATA_INTERVAL` | no | `5d` / `5m` | Storico e durata candele. Intraday: Yahoo consente max `60d` (il periodo viene ridotto in automatico). Azioni giornaliere: `2y` / `1d` |
| `SHORT_WINDOW` / `LONG_WINDOW` | no | `20` / `50` | Finestre delle SMA |
| `STRATEGY` | no | vuota = `moving_average_crossover` | Strategia del bot per nome: `moving_average_crossover`, `rsi_macd_fuzzy` o `volatility_breakout` (elenco in `/api/strategies`). Maiuscole e spazi ai bordi non contano; un nome sconosciuto blocca l'avvio |
| `STRATEGY_PARAMS` | no | vuota = parametri predefiniti | Oggetto JSON con i soli campi propri della strategia scelta, per esempio `{"rsi_window": 7, "threshold": 0.05}` (interi per i campi interi, niente `true`/`false`); campi sconosciuti o fuori limiti bloccano l'avvio. Per le medie mobili le finestre si impostano con `SHORT_WINDOW`/`LONG_WINDOW` (con `STRATEGY_PARAMS` è un errore). Valgono anche da predefiniti dei campi di quella strategia in `/api/backtest` |
| `INITIAL_CAPITAL` / `FEE_BPS` | no | `10000` / `5` | Capitale iniziale del paper broker e commissioni (bps). `FEE_BPS` non numerico, negativo o ≥ 10000 blocca l'avvio con un errore (prima ricadeva su 5 in silenzio). `INITIAL_CAPITAL` deve stare tra 1 e 1e12 come in `/api/backtest`: fuori da quei limiti, `nan` o `inf` bloccano l'avvio; un valore non numerico (per esempio `abc`) ricade invece sul predefinito `10000` |
| `SLIPPAGE_BPS` | no | `0` | Slippage in punti base sul prezzo eseguito dal paper broker, a sfavore (consigliato `5`); è anche il predefinito di `/api/backtest`. Un valore non numerico, negativo o ≥ 10000 blocca l'avvio con un errore; `tools/bot_once.py` lo scrive in `status.json` (`last_error`) ed esce con 1 |
| `POSITION_SIZE_PCT` | no | `100` | % della liquidità investita a ogni BUY (quantità frazionaria), limitata a 0-100. `nan` o `inf` bloccano l'avvio con un errore; un valore non numerico (per esempio `abc`) o vuoto ricade sul predefinito `100` |
| `TRADE_QUANTITY` | no | `0` | Se > 0, quantità fissa per ogni BUY (ha la precedenza); con 0 o meno si usa `POSITION_SIZE_PCT`. `nan`, `inf` o `-inf` bloccano l'avvio con un errore (prima `inf` fermava il motore e `nan`/`-inf` ricadevano in silenzio sulla percentuale); un valore non numerico o vuoto ricade sul predefinito `0` |
| `SIZER` | no | vuota = `auto` | Dimensionamento: `auto` (`TRADE_QUANTITY` > 0, altrimenti `POSITION_SIZE_PCT`: il bot di sempre), `percent`, `fixed` (richiede `TRADE_QUANTITY` > 0) o `volatility` (rischio fisso per trade con l'ATR della candela del segnale, tetto `POSITION_SIZE_PCT`). `TRADE_QUANTITY` > 0 vale solo con `auto` o `fixed`. Maiuscole e spazi ai bordi non contano; altro testo blocca l'avvio |
| `SIZER_RISK_PCT` / `SIZER_ATR_MULT` | no | `1` / `2` | Con `SIZER=volatility`: % della cassa rischiata per trade e stop teorico in multipli dell'ATR. Numeri finiti, maggiori di 0 e al massimo 100, controllati all'avvio anche con un altro `SIZER`; testo non numerico blocca l'avvio, vuoto = predefinito |
| `SIZER_ATR_WINDOW` | no | `14` | Candele dell'ATR di Wilder (intero da 1 a 500); fuori limiti o non intero blocca l'avvio |
| `LOOP_INTERVAL_SECONDS` | no | `60` | Frequenza del ciclo del bot |
| `RISK_MAX_DRAWDOWN_PCT` | no | `0` (spento) | Pausa per i nuovi BUY quando l'equity scende di questa % sotto il picco; richiede `RISK_COOLDOWN_BARS` ≥ 1. Tra 0 e 100 (escluso); `nan`, `inf`, testo o fuori limiti bloccano l'avvio |
| `RISK_COOLDOWN_BARS` | no | `0` (spento) | Candele di pausa dopo il drawdown o dopo una chiusura in perdita (intero da 0 a 10000) |
| `RISK_STOP_LOSS_PCT` | no | `0` (spento) | Stop delle protezioni: vende al prezzo del ciclo se scende di questa % sotto il prezzo d'ingresso; poi nessun rientro finché il segnale non torna a 0. Tra 0 e 100 (escluso) |
| `RISK_DAILY_LOSS_PCT` / `RISK_DAILY_PROFIT_PCT` | no | vuote o `0` (spenti) | Limiti della giornata: perdita o guadagno del giorno (equity attuale / equity al close della prima candela chiusa del giorno − 1) che fanno vendere al prezzo del ciclo e fermano i BUY fino alla giornata dopo (UTC o seduta della borsa); con candele giornaliere non scattano mai. Con la perdita accesa vale anche il budget del giorno: un BUY non può far superare il limite, serve almeno uno stop. Tra 0 e 100 (escluso); testo, `nan` o fuori limiti bloccano l'avvio |
| `STOP_LOSS_PCT` / `TRAILING_PCT` | no | vuota o `0` (spenti) | Stop della strategia nel bot: la stessa regola del backtest a eventi `close`, dalla candela chiusa dopo quella dell'acquisto, vendita al livello (o all'open se apre oltre). Numero finito tra 0 (spento) e 100 (escluso); testo, `nan` o fuori limiti bloccano l'avvio. Diversi da `RISK_STOP_LOSS_PCT`: vedi «Strategia per nome, lente e stop nel bot» |
| `TRAILING_CHANNEL_BARS` | no | vuota (spento) | Trailing sul canale: intero tra 2 e 200, numero di candele del minimo mobile. Il livello è il minimo delle `N` candele chiuse prima, sale e non scende mai nel trade, e riparte a ogni ingresso; uscita `trailing_channel`. Vuoto = spento; `0`, testo o fuori limiti bloccano l'avvio. Stessa regola del backtest, per lo stato del bot vedi `strategy_exits.trade.channel_level` |
| `TAKE_PROFIT_PCT` | no | vuota o `0` (spento) | Take profit della strategia nel bot, stessa regola; tra 0 (spento) e 1000 (compreso) |
| `STATE_DB_PATH` | no | vuota (spento) | File SQLite dell'archivio del bot: conto, ordini, equity e segnali, una transazione per ciclo; al riavvio il conto riparte da lì. Solo con `BROKER=paper` e solo per il bot dell'API (vedi sotto) |
| `DATASET_DIR` | no | `auto` | Cartella dei dati delle ultime prove per `dataset=`: `auto` = cartella temporanea del sistema + `qts-datasets` (`/tmp/qts-datasets` nel container, permessi 0700, si perde a ogni deploy); vuota o `off` = spento. Vedi «Dati ripetibili» sotto la tabella |
| `DATASET_MAX_FILES` | no | `50` | Numero massimo di file dell'archivio dei dati (da 1 a 1000; oltre si tolgono i meno usati). Fuori dai limiti o non intero blocca l'avvio |
| `DATASET_MAX_MB` | no | `100` | Spazio massimo dell'archivio dei dati, in MB (da 1 a 10000). Fuori dai limiti o non intero blocca l'avvio |
| `AUTO_START_BOT` | no | `true` | Avvia il bot all'avvio del server e dopo ogni riavvio |
| `DATA_QUALITY_BLOCK` | no | `false` | Qualità delle candele (`utils/candle_checks.py` e `utils/market_calendar.py`): con `true` sospende i nuovi BUY per candele non valide fra quelle che decidono gli ordini o per buchi nell'ultima ora; le uscite passano. Vedi «Qualità delle candele» sotto la tabella |
| `ENTRY_AFTER_NEW_CROSS` | no | `false` | Con `true`, dopo un avvio del bot (o la presa della staffetta) niente BUY finché il segnale non passa da 0 a 1: non si entra a metà di un trend; il BUY saltato è in `skipped`. Lo 0 conta solo su dati veri e con gli ordini non sospesi. Nel bot senza VM (`tools/bot_once.py`) l'attesa passa da una run all'altra in `status.json` (`entry_await_cross`; in uno stato di prima si deduce dall'ultimo segnale salvato) |
| `RATING_FILTER` | no | `off` | Filtro dei nuovi BUY sul consenso tecnico giornaliero: `off` o vuota (spento, nessun download), `not_sell` (niente BUY con «vendita» o «vendita forte»), `buy` (BUY solo con «acquisto» o «acquisto forte»). Consenso non disponibile = niente BUY; vendite e stop passano sempre. Altri valori = errore all'avvio. Il backtest lo simula con il parametro `rating_filter`. Vedi «Consenso tecnico» |
| `JOBS_ENABLED` | no | `true` | Calcoli in background (`POST /api/jobs`): con `false` la POST risponde 404 e restano le GET. Valori ammessi: `1/true/yes/on`, `0/false/no/off` o vuota (predefinito); altro = errore all'avvio |
| `JOBS_RUNNER` | no | `process` | `process`: ogni calcolo in un processo figlio, che l'annullamento e la scadenza fermano durante il calcolo (il download dei dati non si interrompe); `thread` solo per sviluppo (il calcolo non si interrompe, il risultato si scarta) |
| `JOB_TIMEOUT_SECONDS` | no | `120` | Scadenza di un calcolo in background, dall'inizio del caricamento dei dati; intero tra 5 e 600 |
| `JOBS_MAX_QUEUED` | no | `3` | Calcoli in attesa oltre a quello in corso; intero tra 0 e 10. Oltre, la POST risponde 503 con `Retry-After: 5` |
| `JOBS_REQUIRE_API_KEY` | no | `false` | Con `true` creare e annullare un calcolo chiede `X-API-Key` (`CONTROL_API_KEY`); per predefinito sono pubblici come gli studi GET, che fanno lo stesso calcolo. Con `true` e `CONTROL_API_KEY` vuota il server parte, ma POST e cancel dei lavori rispondono 503 (chiusi, mai aperti per sbaglio) e l'avvio scrive un ERROR. Stessi valori ammessi di `JOBS_ENABLED` |
| `BROKER` | no | `paper` | `paper`, `alpaca`, `ccxt` (sulla VM è fissato a `paper` in `deploy/compose.yml`) |
| `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` | se `BROKER=alpaca` | — | 🔐 **Segreti**: solo come secret, mai nel repo |
| `ALPACA_BASE_URL` | no | paper endpoint | `https://paper-api.alpaca.markets` |
| `CCXT_EXCHANGE` / `CCXT_API_KEY` / `CCXT_SECRET` | se `BROKER=ccxt` | — | 🔐 **Segreti** dell'exchange |
| `CCXT_SANDBOX` | no | `true` | Usa la testnet dell'exchange |

**Alpaca come fonte dei dati (`DATA_SOURCE=alpaca`).** Seconda fonte per le candele di **azioni ed ETF USA**,
dalle Market Data API v2 di Alpaca (piano Basic gratuito, feed **IEX**) in `utils/data_fetcher.py`; per i simboli di
`SYMBOL` che Alpaca non dà (crypto, forex, indici `^…`, borse non USA, intervalli diversi da 1m, 5m, 15m, 30m, 1h e 1d)
si usa Yahoo, scritto in `data.warnings` («… dati da Yahoo (DATA_SOURCE=alpaca)»). La fonte usata compare come
`alpaca-iex` in `data.source`, `last_data_source_used`, `signal.data_source` e nella riga «Sorgente dati»: nessuna chiave
nuova nelle risposte. **Nessun ordine verso Alpaca**: il broker resta `paper`.

- *Chiavi.* Si creano nella dashboard di Alpaca (account gratuito, anche solo paper), sezione API Keys: un id e un segreto.
  Si passano **solo** come variabili d'ambiente `ALPACA_API_KEY_ID` e `ALPACA_API_SECRET_KEY` (in locale nel `.env`, che
  non va nel repo); senza, l'avvio con `DATA_SOURCE=alpaca` si ferma con un errore che nomina le due variabili. Non sono
  `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` del broker. Le chiavi non compaiono nei log, in `/api/status`, in
  `/api/data-health` né nel sito senza server (che resta su Yahoo e sui dati salvati).
- *Limiti del piano Basic.* 200 richieste al minuto (un limitatore comune per processo; ogni pagina di barre è una
  richiesta) e solo il feed IEX. Con un 429 il bot aspetta 1, 2 e 4 secondi (il `Retry-After` non si usa) e poi dichiara
  l'errore, senza raffiche di tentativi. Dati giornalieri rettificati (`adjustment=all`), indice in UTC senza fuso.
- *`DATA_FALLBACK=yahoo`.* Se Alpaca non risponde si scarica da Yahoo: `requested_source` resta `alpaca-iex`, `source`
  è `yahoo`, `fallback` è vero, e gli ordini **non** si sospendono; se anche Yahoo fallisce, o `DATA_FALLBACK` è vuota,
  c'è la serie mock e gli ordini si sospendono come con Yahoo (`mock_fallback`).
- *Differenze di IEX.* IEX è una sola borsa: i **volumi sono parziali** e i titoli poco scambiati hanno **minuti
  senza candela**. Con `alpaca-iex` e candele intraday i buchi sono un avviso («N minuti senza scambi su IEX») e non
  sospendono i BUY nemmeno con `DATA_QUALITY_BLOCK=true`; prezzi ≤ 0, high < low e candele anomale valgono come con
  Yahoo. Su un titolo poco scambiato l'**ultima candela può essere «vecchia»**: oltre il limite di età (`max_bar_age`)
  il bot sospende gli ordini per «dati vecchi».
- *Confronto.* `python -m utils.data_health --compare SPY [--period 1mo --interval 1d]` scarica le stesse giornate da
  Yahoo e da Alpaca e stampa per giorno candele, ultimo close e differenza in %, più i totali; esce con 0 solo se tutte
  e due le fonti rispondono. Usa la rete e le chiavi, non fa ordini.
- *Deploy.* `deploy/compose.yml` **non** passa le chiavi al container: finché non c'è una voce a parte, la fonte
  `alpaca` funziona solo in locale (e non nei workflow).

**Qualità delle candele (`DATA_QUALITY_BLOCK`).** A ogni ciclo `utils/candle_checks.py` controlla le
candele scaricate: errori (prezzi ≤ 0 o non numerici, high < low) e avvisi (buchi nella serie, volume a zero;
per i forex il volume non si guarda). Il risultato è in `/api/status` → `data.quality` e in `/api/data-health` →
`quality`: i conteggi riguardano **tutta la serie scaricata** (solo informazione, con un avviso nei log), mentre
`window` riguarda **le candele che decidono gli ordini**, cioè le ultime chiuse usate dal segnale (`bars_needed`)
più la barra del prezzo del ciclo, e `window.recent_gaps` i **buchi dell'ultima ora** prima dell'ultima candela
scaricata (`{window_minutes, since, gaps, last}`; con candele giornaliere o più lunghe, l'ultima coppia).

*Calendari delle borse* (`utils/market_calendar.py`): i buchi si contano con le sedute
della borsa del simbolo, scritte in `quality.calendar` (`name`, `label`, `holidays_through`):

| Simbolo | Calendario | Sedute |
|---|---|---|
| senza suffisso (anche `BRK-B`, `BF-B`), `^GSPC`, `^IXIC`, `^DJI`, `^RUT`, `^VIX` | `XNYS` (NYSE/Nasdaq) | 09:30-16:00 di New York (ora legale dal 2007), chiusure anticipate alle 13:00 |
| `.T`, `^N225` | `XTKS` (Tokyo) | 09:00-11:30 e 12:30-15:25 JST più l'asta delle 15:30 (fino al 4/11/2024 chiusura alle 15:00) |
| `.HK`, `^HSI` | `XHKG` (Hong Kong) | 09:30-12:00 e 13:00-16:00 HKT; mezze giornate 09:30-12:00 |
| `…=X` | `FX` | dalla domenica alle 17:00 al venerdì alle 17:00 di New York (prima e ultima ora tollerate); pause dalle 17:00 della vigilia di Natale e di capodanno a fine giornata UTC della festa |
| crypto (`BTC-USD`…) | `24/7` | sempre aperto |
| altri suffissi (`.MI`, `.L`, `.DE`…) e futures (`GC=F`, `ES=F`) | nessuno | regola generica di prima |

Intraday un buco è un tratto di mercato aperto senza candele più lungo di 1,5 candele: pause pranzo, notti,
fine settimana, festività e mezze giornate non sono buchi, una seduta mancante o un buco dentro la seduta sì;
le candele fuori seduta (aste, mock 24/7) non contano. In giornaliero manca almeno una seduta prevista fra due
candele (più severo di prima, che tollerava fino a 4 giorni). Settimanali e mensili non cambiano. Le festività
e le mezze giornate sono tabelle proprie per il **2024-2027**, trascritte dalle pagine ufficiali di NYSE, JPX
(più il calendario dei giorni festivi del Cabinet Office per il 2024-2025) e dalle circolari HKEX, con l'elenco
delle fonti e la data di consultazione nel docstring del modulo: **vanno aggiornate ogni anno** (un test
promemoria fallisce dal 1/10/2027). Fuori dagli anni coperti, in tutti e due i sensi (dopo il 2027, e prima:
Tokyo e Hong Kong prima del 2024, New York dal 2007 al 2023), le borse usano le sedute dei giorni feriali con la
pausa pranzo, senza festività, e un buco conta solo dentro lo stesso giorno di borsa: con candele intraday una
seduta intera mancante non si vede; le giornaliere tornano alla regola generica. Per i dati oltre l'ultimo anno
il bot lo scrive una volta nei log, e la pagina mostra fino a quale anno arrivano le tabelle (`holidays_through`). Le tolleranze del forex e l'asta di Tokyo sono regole prudenti non verificate
su dati reali di Yahoo.
Niente librerie né database dei fusi (gira anche nel sito senza server, Pyodide con pandas 3).

*Blocco.* Con `DATA_QUALITY_BLOCK=true` (spento per predefinito) si sospendono i **nuovi BUY** per un errore
dentro `window` (`block_reasons` contiene `"candle_errors"`) o per un buco nell'ultima ora (`"recent_gaps"`:
«buchi nelle candele dell'ultima ora (n, ultimo da … a …): nessun nuovo BUY»); `orders_blocked` unisce i motivi.
Le uscite (SELL del segnale e stop delle protezioni) passano lo stesso, perché chiudere una posizione è più
prudente che restarci dentro con dati dubbi, e questi cicli non contano fra i `blocked_cycles` del bot senza VM.
Una candela rotta o un buco vecchi non sospendono nulla; con il blocco spento i buchi restano avvisi e i
conteggi compaiono lo stesso in `window.recent_gaps`. `blocked_since` dice da quando dura; nei log un WARNING
quando i motivi cambiano, un INFO al massimo ogni ora quando si ripetono e un ERROR se i nuovi BUY restano
sospesi da più di max(2 ore, 2 candele) (con le giornaliere 2 giorni), poi con la stessa cadenza. Se un'altra
sospensione ha la precedenza (dati vecchi o mercato chiuso, dati insufficienti, archivio) l'avviso tace e
l'attesa riparte da lì. `blocked_since` e `quality_alerted_at` sono ISO in UTC con «+00:00», come `evaluated_at`.
Nel bot senza VM `blocked_since` passa da una run all'altra in `status.json` (`quality_blocked_since`,
`quality_alerted_at`; valori illeggibili ripartono da zero con un avviso) e, passata la soglia, la run mostra
un avviso giallo, non una run rossa.
Con il blocco acceso anche `/api/data-health` risponde 503 con il motivo: un buco recente (per esempio Yahoo che
salta una candela crypto) fa fallire il `curl -f` del controllo dopo un deploy.

*Candela anomala.* Solo con candele **intraday** (sotto il giorno; 1d e più lunghe non si controllano:
lì i salti grandi sono veri, i campi sono `null`) `suspicious_bars(data, window=20, k=8)` segnala una candela se il
suo `close` dista dalla **mediana dei close delle 20 candele precedenti** più di **8 volte la MAD** di quelle stesse
candele (MAD minima **0,1% della mediana**, per le serie piatte) **e** dista altrettanto anche dal close della
candela precedente: così un salto vero, che resta allo stesso livello, segnala solo la prima candela. Usa solo
candele precedenti (niente look-ahead) e le prime 20 non sono mai sospette. Il conteggio e l'ultima candela sono in
`quality.suspicious_bars` e `quality.last_suspicious_bar` (con un avviso in `warnings`, senza toccare `ok` né
`errors`), nelle ipotesi del backtest (`assumptions.candle_quality`, solo conteggio: i risultati non cambiano, nel
browser come sul server). Nel bot, se l'**ultima candela chiusa** è sospetta, **nessun nuovo BUY in quel ciclo**
(sempre, anche con `DATA_QUALITY_BLOCK` spento): `block_reasons` contiene `"suspicious_bar"`, `window.suspicious_bar`
la candela, il motivo è in `orders_blocked` (e `/api/data-health` risponde 503 per quel ciclo) e nei log un WARNING
una volta sola per candela. Con `DATA_QUALITY_BLOCK=true` anche le **uscite della strategia** non usano la candela sospetta: il SELL da
segnale a 0 aspetta la candela successiva (solo quello: qualsiasi uscita con un motivo di rischio, come
`RISK_STOP_LOSS_PCT` e gli altri motivi delle protezioni, passa subito); per `STOP_LOSS_PCT`, `TAKE_PROFIT_PCT`,
`TRAILING_PCT` la candela sospetta **non conta mai come candela d'uscita**, nemmeno ai cicli dopo: la sorveglianza la
salta (nessuna uscita su di essa e il suo massimo non entra nel picco del trailing), livelli e stato avanzano sulle
candele normali, e uno stop già scattato su una candela normale precedente parte subito. Quindi un tick sbagliato
che poi torna al prezzo normale non fa vendere; se il prezzo resta basso, lo stop scatta sulla candela dopo, con il
suo prezzo. Con il blocco spento la sorveglianza è quella di prima (stessa del backtest).
*Limite noto:* le medie mobili e gli indicatori contengono il valore anomalo per alcune candele; un incrocio nato da
un tick sbagliato non è annullato: il blocco ferma solo il BUY sulla candela sospetta. Una candela anomala non azzera nemmeno
l'attesa del primo incrocio (`ENTRY_AFTER_NEW_CROSS`), e un segnale che torna a 0 proprio su una candela anomala fa
slittare di una candela il rientro dopo un'uscita della strategia. Dopo un riavvio il picco del trailing si ricostruisce
dai massimi disponibili, compreso un eventuale massimo anomalo. Cambiare `window` e `k` vuol dire cambiare le costanti
`SUSPICIOUS_WINDOW` e `SUSPICIOUS_K` di `utils/candle_checks.py`.

**Archivio facoltativo (`STATE_DB_PATH`).** Con la variabile impostata il bot dell'API scrive
a ogni ciclo, in una sola transazione SQLite, l'istantanea del conto (`broker.to_state()`, riscritta
solo quando cambia), lo storico dei segnali, l'ultimo segnale, lo stato delle protezioni, la memoria del
BUY rifiutato e il numero di cicli (tabella `snapshots`, una riga), più gli ordini non ancora archiviati
(`orders`: tutti quelli del conto, così una scrittura fallita non ne perde nessuno), una riga di equity
su dati veri (`equity_snapshots`) e il segnale solo quando cambiano chiave, azione, ordini sospesi o
nota delle protezioni (`signals`); la versione dello schema è in `meta`. In `equity_snapshots` la colonna
`order_reason` ha il motivo di un ordine eseguito che non viene dal segnale (`risk_stop_loss`); in un
archivio di prima si aggiunge da sola all'apertura. `GET /api/bot/equity?limit=` (al massimo 5000 righe) restituisce
`{symbol, initial_capital, source, rows}`: con l'archivio acceso le righe vengono da `equity_snapshots`
(`source` = `state_db`, sopravvivono al riavvio), altrimenti dalla memoria del processo (`memory`, al massimo
2000 righe, si azzerano al riavvio). Se alcune scritture dell'archivio sono fallite, i cicli che mancano si
prendono dalla memoria (`state_db+memory`): l'ultima riga è sempre il conto attuale. `GET /api/bot/equity/monthly`
restituisce i mesi del conto paper (`{symbol, initial_capital, source, reserve, rule, first,
last, cycles, months, summary, notes}`, regola in `core/bot_months.py`): con l'archivio da **tutte** le righe di
`equity_snapshots` con una query aggregata (due righe lette per mese, non le ~525 000 dell'anno), altrimenti dalla
memoria con una nota; le scritture fallite non si coprono con la memoria e una nota lo dice. Cache di 60 s, una
lettura alla volta, mai chiamata dal ciclo del bot; `reserve` vero sul server di riserva (Render). Un numero non
finito (valori validi ma estremi) diventa `null`, mai `Infinity`. All'avvio il conto si ricarica
con `PaperBroker.from_state` (riconciliato con i suoi ordini; per i nuovi ordini valgono `FEE_BPS` e
`SLIPPAGE_BPS` della configurazione).

- **Crescita**: sulla VM (un ciclo al minuto) `equity_snapshots` cresce di circa 525 000 righe l'anno
  (qualche decina di MB): le righe più vecchie di un anno si cancellano da sole. `signals` cresce di
  circa una riga per candela; l'istantanea pesa quanto `broker.json` (cresce con gli ordini).
- **Giornale WAL** con `synchronous=NORMAL`: chi legge non blocca chi scrive; dopo un'interruzione di
  corrente si possono perdere gli ultimi cicli, ma il file resta integro. Il WAL **non funziona su
  filesystem di rete** (NFS, SMB): il file va su un disco locale. Per una copia di sicurezza si usa
  `sqlite3 bot.db ".backup copia.db"` (o `Connection.backup` di Python), non la copia del file mentre
  il bot scrive.
- **Un solo bot per archivio**: un lock esclusivo su `<file>.lock` per tutta la vita del processo. Un
  secondo processo (o un secondo motore nello stesso processo) sullo stesso file non lo apre e ha gli
  ordini sospesi («già in uso»). Su un filesystem che non supporta il lock (ENOLCK, ENOTSUP, tipico dei
  dischi di rete) l'archivio non si apre e il motivo lo dice («il filesystem non supporta il lock»). Il
  file `<file>.lock` resta dopo ogni avvio: se c'è il lock ma non l'archivio (cancellato o spostato),
  il bot riparte da un conto nuovo, che è legittimo e non sospende gli ordini, ma scrive un avviso nei
  log e in `state_db.warning` («archivio mancante ma lock presente: possibile perdita dell'archivio»).
- Un errore di scrittura (disco pieno, file bloccato) **non ferma il ciclo**: compare nei log come
  errore e in `/api/status` → `state_db` (`path`, solo il nome del file; `last_error`, `failed_writes`,
  `writes`, `last_write_at`, `loaded`, `loaded_cycles`, `suspended`; `null` se spento), e il ciclo dopo
  riprova. Se però il file è stato **cancellato o sostituito** mentre il bot gira, il bot non scrive su
  un file scollegato: ordini sospesi finché non si controlla l'archivio e si riavvia.
- Un archivio **non utilizzabile** (file non SQLite, versione diversa, JSON rotto, conto che non torna
  con i suoi ordini, file vuoto di 0 byte che esisteva già, istantanea mancante con ordini o equity
  presenti, cartella inesistente, archivio in uso da un altro processo) **non si sostituisce mai con un
  conto nuovo**: il bot parte con gli ordini sospesi e il motivo in `orders_blocked` («archivio …
  non utilizzabile, ordini sospesi …», anche in `/api/data-health`, che risponde 503), in `/api/status`
  il conto compare come «non disponibile» invece di un conto nuovo, e il file non si tocca; va
  controllato o spostato a mano. È nuovo solo un file che non esiste o un archivio creato dal bot e mai
  scritto.
- Solo con il broker paper (con un altro broker l'archivio resta spento e `state_db` dice perché) e
  solo quando il motore crea da sé il broker: `tools/bot_once.py` (bot senza VM) la ignora, il suo
  stato resta nei file del branch `bot-state`.
- **Sulla VM non si attiva da solo**: servono la variabile e un volume per il file in
  `deploy/compose.yml`, che non si cambia senza una richiesta esplicita dell'utente; finché non c'è, lo
  stato resta in memoria come descritto sotto.

**Dati ripetibili (`dataset=`).** Ogni risposta del backtest ha in
`assumptions.dataset_sha256` l'impronta dei dati usati. Passandola come `dataset=<impronta>` a
`/api/backtest`, `/api/backtest/costs`, `/holdout`, `/monte-carlo`, `/signal-study` e `/grid` (e ai lavori
`POST /api/jobs`) la prova si rifà sugli stessi dati: la risposta ha la stessa forma, e con gli stessi
parametri è identica byte per byte alla prima.

- **Dove stanno i dati**: a ogni backtest o studio il server salva le candele usate in
  `DATASET_DIR` (`<impronta>.npz`, numpy compresso letto senza pickle; circa 20 KB per due anni
  giornalieri, 0,6 MB per 60 giorni a 5 minuti). Con `dataset=` si usano quei dati se hanno lo stesso
  simbolo, intervallo e periodo, senza scaricare nulla; altrimenti i dati di oggi, se hanno ancora
  quell'impronta; altrimenti la risposta è **404** con il motivo («Dati con impronta … non disponibili per
  …»). Un file rovinato si toglie e si riscarica; un errore di scrittura finisce nei log (una volta per
  tipo) e non ferma mai la richiesta.
- **Limiti**: al massimo `DATASET_MAX_FILES` file e `DATASET_MAX_MB` MB; oltre si tolgono quelli usati
  meno di recente. Il nome del file nasce solo dall'impronta validata (64 caratteri 0-9 a-f), quindi
  il parametro non può indicare altri percorsi. L'archivio legge, conta e cancella solo i suoi file
  (`<impronta>.npz` e i temporanei `<impronta>.<16 esadecimali>.tmp`): ogni altro file nella cartella resta.
- **Cartella**: se non c'è la crea l'archivio con permessi 0700 (anche se sparisce mentre il server gira).
  Una cartella che esiste già si usa solo se è dell'utente del server e senza permessi per gruppo e altri
  (0700 o più stretti); altrimenti l'archivio si spegne, il motivo è nel log all'avvio («Archivio dei dati
  dei backtest spento: … servono 0700 …») e i permessi non si toccano: si correggono a mano
  (`chmod 700`) o si sceglie un'altra `DATASET_DIR`. I backtest continuano a funzionare, senza `dataset=`
  dall'archivio.
- **Stessa impronta, metadati diversi**: un file salvato si usa solo con lo stesso simbolo, intervallo e
  periodo; per esempio una prova fatta con `period=max` non si rifà con `period=10y` anche se i dati
  fossero gli stessi.
- **Non persistente**: sulla VM la cartella è `/tmp/qts-datasets` nel container e si svuota a ogni deploy
  (un volume richiederebbe di cambiare `deploy/compose.yml`, decisione dell'utente, come per
  `STATE_DB_PATH`). Il sito senza server non ha l'archivio: `dataset=` vale finché lo snapshot (o il
  mock) del giorno ha la stessa impronta, poi dà lo stesso testo del 404.
- **Errori 422**: un'impronta malformata («dataset deve essere un'impronta SHA-256 di 64 caratteri
  esadecimali …») e `dataset` con più simboli (`/api/backtest/multi`: «dataset non vale con più simboli …»).
  In `/api/backtest/multi` il controllo di `dataset` viene prima di quello di `symbols`. Un `dataset`
  ripetuto nella query segue la regola degli altri parametri: negli studi (e in multi) valori diversi sono
  un 422 «ripetuto con valori diversi», in `/api/backtest` e `/costs` vale l'ultimo.

### Note operative

- **Sempre attivo**: sulla VM il bot gira 24/7, senza sleep e senza ping esterni.
- **Stato in memoria**: posizioni del paper broker e log si azzerano a ogni
  deploy/riavvio del container. Per conservarli c'è l'archivio facoltativo
  `STATE_DB_PATH` (vedi sopra), che sulla VM richiede la variabile e un volume in
  `deploy/compose.yml`, da aggiungere solo su richiesta dell'utente.
- **Log**: sulla VM `sudo docker logs -f quanttradingsystem`, oppure `/api/logs`.
- **Yahoo Finance** può limitare le richieste da IP cloud: in quel caso il
  sistema passa automaticamente ai dati mock e lo segnala nei log e in
  `last_data_source_used` dello stato.
- Un solo processo uvicorn (nessun `--workers N`): il bot vive nel processo
  web e più worker creerebbero più bot indipendenti.


---

📡 Signals: [free trading signals — daily picks](https://194-242-56-10.sslip.io/m/gh)
