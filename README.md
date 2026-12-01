<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/hero-dark.png">
    <img src="docs/hero.png" width="100%" alt="Webull Auto Take-Profit. Buy fills, take-profit placed. A console window in live mode shows a fill of 25 SPY 27 Nov 727 PUT at 3.40 getting three take-profit sells, 13 at 3.50, 7 at 3.60 and 5 at 3.80, then F13 pressed: close, and the position closed at 3.47. Beside it, a card for that fill with its three sell limits, and two keys: F13 for close and F14 for cancel, from any window.">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/MrSinux/WebullAutoTakeProfit/actions/workflows/ci.yml"><img src="https://github.com/MrSinux/WebullAutoTakeProfit/actions/workflows/ci.yml/badge.svg" alt="CI status"></a>
  <img src="https://img.shields.io/badge/version-1.3.1-0f766e" alt="Version 1.3.1">
  <img src="https://img.shields.io/badge/python-3.10%2B-3776AB" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/platform-Windows-0078D4" alt="Platform: Windows">
  <img src="https://img.shields.io/badge/broker-Webull%20Malaysia%20OpenAPI-555555" alt="Broker: Webull Malaysia OpenAPI">
  <img src="https://img.shields.io/badge/licence-all%20rights%20reserved-lightgrey" alt="Licence: all rights reserved">
</p>

**Webull Auto Take-Profit** (`autotp`) places your take-profit for you. Each time one of your option buys fills on Webull, it places a sell limit for the same contracts at your fill price plus your take-profit: buy 40 at 3.50 with $10 a contract, and it sells 40 at 3.60. The take-profit can also be a percent of your fill, or several targets that each take a share of the contracts.\
It runs on your Windows PC while you trade, through Webull Malaysia's official OpenAPI and Python SDK, so it covers every single-leg option buy you place, from any device (bracket orders keep their own exits). When you want out, `close` cancels its sells and sells the position at the best bid, and `cancel` takes its sells down. Both work from a key too, even with Webull in front, so a macro pad can do it in one press.\
The first time, it runs in dry run, where it only shows what it would place. Real orders start when you type `live`, and it stays live, even after a restart, until you type `dry`.\
One Python file (the standard library plus Webull's SDK), `Decimal` for every price, and 92 tests that run on every push to `main`.

**How it all works, day to day: read the [guide](GUIDE.md).** Your trading day, every kind of take-profit, `close` and `cancel`, the keys and a macro pad, what the window tells you, and what to do when something looks wrong.

> [!NOTE]
> **Unofficial, and at your own risk.** A personal tool, shared as is, with no warranty. It is not affiliated with, endorsed by or supported by Webull, and Webull is named here only to describe what it works with.

> [!WARNING]
> **In live mode it places real orders on your account, and it never places stop-losses.** If the price drops, your position stays open with only the take-profit working, and only until the close: the take-profit is a DAY order and isn't placed again. A fill it sees in dry run or while paused, or one that happens while it isn't running, never gets a take-profit later. Watch it in dry run first.

## Set up (once)

1. Install **Python 3.10 or newer** from [python.org](https://www.python.org/downloads/) (tick "Add python.exe to PATH").
2. In this folder, run:

   ```powershell
   pip install -r requirements.txt
   ```

3. **Get your API key.** Log in at [webull.com.my](https://www.webull.com.my), click your avatar, then **Developer Tool > API Management > My Application**, and apply. Approval takes 1 to 2 business days. Once approved: **API Keys Management** > register an app (any name) > **Generate Key**.
4. **Add the key.** Run `python autotp.py` once: it makes `config.ini` from `config.example.ini` and stops. Paste the App Key and App Secret into `config.ini`.
5. **Connect.** Run:

   ```powershell
   python autotp.py --check
   ```

   The first time, Webull texts you a code and shows a prompt in the Webull app (**Menu > Messages > OpenAPI Notifications > Check Now**). Enter the code within 5 minutes. The approval lasts until the API goes 15 days unused. If you have more than one Webull account, it lists them: paste the one to watch into `account_id`.

## Run it

Double-click **`start.bat`** (or run `python autotp.py`). The window shows the mode, your take-profit and what it watches, then a line for every fill.

The first time, it runs in **dry run**: for each fill it prints the sell it would place, and places nothing. When that looks right, type `live`. Live applies from your next fill: anything bought while it was in dry run gets no take-profit, so place those yourself. `live` and `dry` are saved in `config.ini`, so it starts in the mode you left it in, and the top of the window always says which.

Type these while it runs:

| Command | What it does |
| --- | --- |
| `tp 20` | Take-profit of $20 a contract ($0.20 above your fill). `20` or `$50` on its own works too. From $1 to $1,000 a contract. Saved to `config.ini`. It applies to your next fills; sells already placed stay where they are. |
| `tp 5%` | Take-profit of 5% above your fill price: bought at 3.50, it sells at 3.68 (3.675, rounded up). |
| `tp 50% +10, 30% +20, 20% +40` | Several take-profits, up to five: half the contracts at +$10 a contract, 30% at +$20 and 20% at +$40. Each target can be dollars (`+10`) or a percent (`+5%`). The shares must add up to 100%, and when the contracts don't split evenly the spare ones go to the first targets: 25 contracts become 13, 7 and 5. All of them are placed as soon as the buy fills. `tp 20` goes back to one. |
| `cancel` | Cancel every open sell it placed, straight away. `cancel 729p` cancels just that contract's. Sells you placed yourself in the app are left alone: Webull only lets a program cancel its own orders. |
| `close` | Close the position now: cancel its sells on it, then sell all of it at the best bid. `close 729p` (or `close 731 call`) picks one if you hold more than one; `close all` closes every option you hold. It says how it filled within a few seconds. |
| `status` | Mode, take-profit, what it watches, what it has done since it started, its open sells and its keys |
| `pause` / `resume` | Stop or restart placing take-profits. Fills while paused are skipped, not queued. Not saved: a restart starts placing again. |
| `live` / `dry` | Real sell orders, or dry run, from your next fill. Saved to `config.ini`, so a restart keeps the mode. |
| `help` | The list of commands |
| `quit` | Stop. Sells it already placed stay open in Webull. |

You can also edit `config.ini` while it runs. The take-profit (`dollars_per_contract` or `levels`), mode, `symbols`, rounding, the price-step lists, `poll_seconds`, `close_floor_percent` and the Discord webhook are picked up at the next backup check: within a second in US market hours, within 30 seconds outside them, and later while Webull isn't answering. The `[webull]` settings, `use_events`, `allow_margin`, the `[hotkeys]` and `key_sounds` are only read at start, so restart after changing them. If an editor saves by replacing the file, the current settings stay until the new file is complete. Typed commands apply at once.

<p align="center">
  <img src="docs/console.png" width="100%" alt="The start.bat window, live against a made-up account. It connects, shows the mode, take-profit and keys, and a fill of 40 SPY 27 Nov 728 PUT at 3.50 gets a sell at 3.60. Then tp 50% +10, 30% +20, 20% +40 is typed, and a fill of 25 SPY 27 Nov 727 PUT at 3.40 gets three sells: 13 at 3.50, 7 at 3.60 and 5 at 3.80. close 728p cancels that position's sell and sells it at 3.37; F13 closes the other one, cancelling its three sells and selling at 3.47. status shows 4 placed and no sells open, and quit stops it.">
  <br><sub>What <code>start.bat</code> looks like. The lines are the program's real output from <code>python tools/console_demo.py</code>, which runs it live against a made-up account on your PC, so nothing goes to Webull.</sub>
</p>

### Options when you start it

| Command | What it does |
| --- | --- |
| `python autotp.py` | Run with the settings in `config.ini` |
| `python autotp.py --check` | Connect, show the account, how many option orders are open, your take-profit and mode, then exit |
| `python autotp.py --tp 20` | Set $20 a contract (saved), then run. `--tp 5%` and `--tp "50% +10, 50% +20"` work too. |
| `python autotp.py --dry-run` or `--live` | Set the mode (saved), then run |
| `python autotp.py --config other.ini` | Use a different settings file |

`start.bat` passes these on, for example `start.bat --tp 20`.

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/how-it-works-dark.png">
    <img src="docs/how-it-works.png" width="100%" alt="How autotp works, in three lanes: you, Webull, and autotp on your PC. 1, you buy 40 SPY 27 Nov 728 PUT with a 3.50 limit and it fills. 2, Webull reports the fill as a trade event, with a backup check of your orders every second in US market hours. 3, autotp reads the order: 40 filled at an average of 3.50, 0 of 40 covered, so a sell for 40. 4, it prices the sell: 3.50 plus $10 a contract is 3.60, on SPY's 1-cent step. 5, it places SELL 40 LIMIT 3.60 DAY with an ID made from the buy; in dry run it only prints it. 6, the sell waits in Webull like any order; no stop-loss is placed, and close or F13 gets you out. 7, the take-profit fills: 40 times $10 is $400 before fees, about $368 after. Below: partial fills get one sell per batch, a refused sell is tried again up to four times, a fill seen twice gets one sell, and fills from before it started are left alone. New in 1.3: several take-profits (these 40 contracts as 20 at 3.60, 12 at 3.70 and 8 at 3.90), close on F13, cancel on F14, and keys that work from any window.">
  </picture>
</p>

1. **You buy** an option in the Webull app, the way you already do, on any device.
2. **Webull reports the fill.** autotp listens to Webull's trade events and looks the order up straight away (if Webull's record lags the alert by a moment, it asks again). As a backup, it also reads your open orders and your last 15 minutes of orders, taking turns: one list a second during US market hours (9:25am to 4:20pm New York time), which keeps it inside Webull's limit of 2 calls in 2 seconds, and one every 30 seconds otherwise. So a missed event doesn't mean a missed fill.
3. **It reads the order**: how many contracts filled, and at what average price. A ledger keeps how many of each buy already have a sell, so only newly filled contracts get one.
4. **It prices the sell**: your fill price plus your take-profit (set in dollars a contract, so $10 is $0.10 a share, or as a percent of your fill), rounded up to a valid price step. With several take-profits, the contracts are split between them first.
5. **It places a sell limit** for those contracts (one for each take-profit), good for the day. The ledger makes sure each fill gets one sell, and the order ID is made from the buy, so after a timeout it can check whether an earlier try got through. In dry run it prints the sell instead.
6. **The sell waits in Webull** like any order. You can change or cancel it in the app, or type `cancel` or `close` (or press their keys).
7. **When the price gets there, it fills.** 40 contracts at $10 each is $400 before fees, about $368 after.

## See it in motion

<p align="center">
  <img src="docs/console-in-motion.gif" width="100%" alt="Animated: the same session replayed line by line. A fill gets one take-profit, tp 50% +10, 30% +20, 20% +40 is typed, the next fill gets three sells, close 728p closes one position, F13 closes the other, then status and quit.">
</p>

The same made-up session as the picture above, replayed at its own pace: a fill with one take-profit, three take-profits typed in, a fill that gets three sells, a close by command and a close by key, then `status` and `quit`.

## How it behaves

- **Only fills after it starts.** Fills from before it started are left alone, so a restart never sells positions you're managing yourself. That includes fills while it was stopped: after a restart, they get no take-profit. If an order was partly filled before it started, only the contracts that fill afterwards get a sell.
- **Every option buy on the account**, whoever places it and from wherever. To limit it, list underlyings under `symbols` in `config.ini` (for example `SPY, QQQ`).
- **Single-leg option buys only.** Sells, stocks and multi-leg orders (spreads) are ignored.
- **Bracket orders keep their own exits.** If you attach your own take-profit or stop-loss to a buy (an OTO or OTOCO order in Webull), autotp leaves it alone and says so in the window, so the two never compete for the same contracts.
- **Partial fills**: each batch gets its own sell, priced from that batch's own average. With several take-profits, each batch is split so that the buy as a whole ends up split as planned: 25 contracts filling one at a time still end up 13, 7 and 5.
- **Sells are DAY limit orders.** They show in the Webull app like any order, so you can change or cancel them there. A sell that hasn't filled by the close expires, and autotp doesn't place it again.
- **A new take-profit applies to your next fills**, not to sells already placed.
- **To get out early, type `close`** (or press its key). It cancels its sells on that position, waits a moment for Webull to free the contracts, reads the position again (a take-profit may have filled meanwhile) and sells what's left with a limit 20% under the last price. A sell limit under the bid sells at the best bid straight away, so that limit only matters if the price is collapsing, when it stops the sale going far lower: it then waits in Webull at the limit, and the window says so. If Webull refuses the sell, it tries again up to three more times over two seconds. Getting out in the app instead, cancel its sell first: Webull holds those contracts for the open sell.
- **`close` and `cancel` only touch its own sells.** Webull's API can cancel only orders placed through the API, so a sell you placed in the app stays, and a close of that position is refused until you cancel it in the app (the window says so).
- **Prices land on valid steps, rounded up** (the default), so you always get at least your amount:

  | Options on | Under $3 | From $3 |
  | --- | --- | --- |
  | SPY, QQQ, IWM | 1 cent | 1 cent |
  | Other stocks and ETFs | 1 cent | 5 cents |
  | SPX, SPXW, NDX, NDXP, RUT, RUTW, VIX, VIXW | 5 cents | 10 cents |

  With $10 a contract: SPY bought at 3.50 sells at 3.60, NVDA at 3.52 sells at 3.65, and SPXW at 2.93 sells at 3.10 (3.03 is past $3, where SPXW moves in 10 cents). If Webull refuses a sell, the next try uses the 5 or 10-cent step, in case that option moves in bigger steps than the lists say: a refused NVDA sell at 3.65 is tried again at 3.70. SPY, QQQ and IWM move in 1 cent at every price, so a refused sell there is tried again at the same price. A "too many requests" answer isn't a refusal either: that try is repeated at the same price. Both lists of symbols are in `config.ini`.
- **If a sell still can't be placed** after four tries (with pauses of 0.4, 1 and 2 seconds, longer if Webull is slow to answer), it says so in the window (and in Discord, if you add a webhook). Place that one yourself.
- **Inside Webull's rate limits.** Webull allows 2 calls in any 2 seconds to each order list and to order look-ups. autotp keeps a little under that, leaves a look-up free for a live fill, and handles up to four fills that land together side by side. If Webull still says "too many requests", it leaves more room from then on.
- **No stop-losses.** If the price drops, your position stays open with only the take-profit working. `close` is the way out, when you choose it.
- **Fees**: Webull's fees are about $0.80 a contract round trip on SPY and QQQ options (about $2 on SPXW), so a $10 take-profit on SPY nets about $9.20. Your take-profit is before fees.
- **Every sell is a closing sell** (`SELL_TO_CLOSE`). Webull refuses an option sell without it, on cash accounts too.
- **Margin accounts are refused** unless you set `allow_margin = true`. In a margin account a buy can close a short, and a take-profit sell after it would have no long position to close.
- **It only runs while its window is open.** To cover trades from your phone while your PC is off, run it on an always-on machine.

## Keys from any window (for a macro pad)

While it runs, two keys work from any window, even with Webull in front:

| Key | Runs |
| --- | --- |
| **F13** | `close` |
| **F14** | `cancel` |

F13 and F14 aren't on a normal keyboard, so they can't be pressed by accident: set a macro pad's keys to send them (most programmable pads, QMK or VIA ones included, can send F13 to F24). If yours can't, use a combo such as `Ctrl+Alt+Shift+C` instead. The keys are in `config.ini` under `[hotkeys]`, one `command = key` line each, so any command works on a key (`close all = F15`, `tp 20 = F16`), except `live`, which is always typed. After each press it plays a short sound, and the error sound if the result needs a look (nothing to close, not filled yet, or dry run). A second press while the first is still working is ignored, so a double press can't close twice. Windows only; restart after changing the keys.

## Configuration

Everything is in `config.ini`, which starts as a copy of `config.example.ini`. Each line has a comment that says what it does.

| Section | Setting | Default | What it does |
| --- | --- | --- | --- |
| `[webull]` | `app_key`, `app_secret` | blank | Your API key from Webull. Together they can place orders on your account, so keep them private. |
| | `account_id` | blank | Leave blank with one Webull account. With more than one, the one to watch. |
| | `environment` | `production` | `production` is your real account. `test` is Webull's test environment. |
| `[take_profit]` | `dollars_per_contract` | `10` | Your take-profit, in dollars a contract. `tp 20` changes it. |
| | `levels` | blank | Instead: a percent take-profit (`5%`) or several (`50% +10, 30% +20, 20% +40`). Blank uses `dollars_per_contract`. `tp 5%` and `tp 50% +10, 50% +20` set it. |
| | `mode` | `dry-run` | `dry-run` or `live`. The `live` and `dry` commands change it. |
| | `symbols` | blank | Only these underlyings, for example `SPY, QQQ`. Blank means every option you buy. |
| | `rounding` | `up` | `up` to the next valid step, so you always get at least your amount, or `nearest`. |
| `[advanced]` | `poll_seconds` | `1` | How often the backup check takes a step in US market hours (0.5 at least). Open and recent orders take turns, so each is read every other step. Outside US hours, a step every 30 seconds. |
| | `use_events` | `true` | Use Webull's live fill alerts. |
| | `penny_all_prices` | `SPY, QQQ, IWM` | Options that move in 1-cent steps at every price. |
| | `coarse_ticks` | `SPX, SPXW, NDX, NDXP, RUT, RUTW, VIX, VIXW` | Options that move in 5-cent steps under $3 and 10-cent steps from $3. |
| | `discord_webhook` | blank | A Discord message each time it places a sell, or can't. |
| | `allow_margin` | `false` | Margin accounts only: `true` if every option buy you make opens a new long position. |
| | `close_floor_percent` | `20` | How far under the last price a `close` may sell (1 to 90). It sells at the best bid; this only stops a collapsing price filling it far lower. |
| | `key_sounds` | `true` | A short sound after each key press, the error sound if it needs a look. |
| `[hotkeys]` | `close`, `cancel` | `F13`, `F14` | Keys that run a command from any window. Any command except `live`; two keys for one command with a comma; blank for none. Without this section, F13 and F14. |

## Tech stack

| Layer | Technology |
| --- | --- |
| Language | Python 3.10 or newer: the standard library (`decimal`, `configparser`, `threading`, `logging`, `urllib`) plus Webull's SDK |
| Broker API | Webull Malaysia OpenAPI, through Webull's `webull-openapi-python-sdk` 3.1.2 or newer: orders (v3), accounts (v2) and trade events |
| Fill alerts | Webull's trade events over gRPC, with the SDK's connection printouts kept quiet; up to four fills handled side by side; polling as the backup |
| Rate limits | Its own limiter: 2 calls in any 2 seconds to each order endpoint, with a safety margin that widens if Webull says "too many requests" |
| Prices | `Decimal` throughout, rounded up with `ROUND_CEILING` |
| Settings | `config.ini`, read with `configparser`; a change rewrites only its own line, so comments stay |
| Logs | `logs/autotp.log`, a new file each midnight, 30 days kept; the SDK's own log in `logs/webull_sdk.log`. The window gets its lines through a queue, so selecting text in it never holds up a sell. |
| Keys | Windows' `RegisterHotKey` through `ctypes`, with sounds from `winsound`: nothing extra to install |
| Alerts | The window, plus an optional Discord webhook |
| Tests | `unittest`: 92 tests, most against a fake Webull; three build the SDK's real requests and send nothing |
| CI | GitHub Actions on Windows, Python 3.10 and 3.13 |
| Pictures | HTML pages and a recorded session, taken with Playwright and made smaller with Pillow (`tools/pictures.py`; not needed to run it) |

## Architecture

One process: the main loop (the backup check, and picking up `config.ini` edits), the fill-alerts listener with a pool of up to four workers, so fills that land together are handled side by side, the console that reads your commands, the keys listener (Windows), and a small sender for Discord alerts. Every call to Webull's order lists and order look-ups goes through a limiter that keeps it inside Webull's 2 calls in 2 seconds, with fill alerts first in line; cancels and the positions list have limiters of their own.

```mermaid
flowchart LR
    you["You<br/>Webull app, any device"]
    webull[("Webull Malaysia OpenAPI<br/>2 calls in 2 s per order endpoint")]
    discord["Discord webhook<br/>(optional)"]
    subgraph pc["autotp.py on your PC"]
        alerts["Fill alerts thread<br/>trade event, then the order's detail<br/>(up to 4 fills side by side)"]
        loop["Main loop<br/>backup check: open and recent orders<br/>take turns, a step a second in US hours"]
        engine["TakeProfitEngine<br/>ledger, batch price, retries"]
        price["target_price<br/>fill + take-profit, valid step"]
        console["Console thread<br/>tp, cancel, close, status,<br/>pause, live, dry, quit"]
        keys["Keys thread (Windows)<br/>F13 close, F14 cancel"]
        store["SettingsStore<br/>config.ini"]
        sender["Discord sender thread"]
    end

    you -- "option buy" --> webull
    webull -- "trade event, order detail" --> alerts --> engine
    webull -- "open orders, last 15 min,<br/>orders that just closed" --> loop --> engine
    loop -- "re-reads on change" --> store
    engine --> price
    engine -- "SELL limit, DAY<br/>(live mode)" --> webull
    console -- "tp, live, dry" --> store -- "settings" --> engine
    console -- "pause, status,<br/>cancel, close" --> engine
    keys -- "the same commands" --> console
    engine -- "cancel, positions, close sell<br/>(when you ask)" --> webull
    engine -. "placed, or couldn't place" .-> sender -.-> discord
```

One fill, including what happens when Webull says no or doesn't answer:

```mermaid
sequenceDiagram
    participant W as Webull
    participant A as Fill alerts thread
    participant T as TakeProfitEngine

    W-->>A: trade event (BUY, FINAL_FILLED)
    A->>W: order detail
    W-->>A: 40 filled, average 3.50
    Note over A,T: if Webull's record lags the alert, or Webull is busy,<br/>it asks again after 0.3 s, then 0.7 s
    A->>T: process(order)
    Note over A,T: the backup check calls process() the same way with the orders it reads
    T->>T: ledger: 0 of 40 covered, claim 40
    T->>T: 3.50 + $10 a contract = 3.60, 1-cent step, round up
    alt dry run
        Note over T: prints DRY RUN, would place: SELL 40 @ 3.60 (nothing is sent)
    else live
        T->>W: SELL 40 LIMIT 3.60 DAY, id ATP...Q40
        alt placed
            W-->>T: accepted
        else refused (Webull said no)
            T->>W: after a short pause, try again on the 5 or 10-cent step (SPY, QQQ, IWM: same price)
        else busy (too many requests)
            T->>W: after a short pause, try again at the same price
        else no clear answer (timeout or server error)
            T->>W: after a short pause, look up the earlier IDs, then try again
        end
        Note over T: up to four tries, with pauses of 0.4, 1 and 2 s. Only if all fail: an alert in the window (and Discord, if set)
    end
```

The same buy and filled quantity always give the same client order ID (`ATP`, a hash of the buy's ID, then `Q` and the number of contracts filled so far, then `L1` to `L5` for each take-profit when there are several, with `R1` to `R3` added on retries), so a retry after a timeout can look up whether an earlier try got through before it sends another. A close's ID is `ATPX` and the time; starting with `ATP` too, it can be cancelled like the take-profits.

## Tests

```powershell
python -m unittest discover -s tests -v
```

92 tests, a few seconds, no network and no keys. They cover:

- **Prices**: the price steps, rounding up or to the nearest, crossing $3, never at or below the fill, and US market hours, including the March clock change.
- **The engine**: full and partial fills, the same fill seen twice or by nine triggers at once, fills from before the start, a resting order that fills after leaving the 15-minute window, sells, stocks and spreads ignored, the `symbols` filter, bracket orders left to their own exits, dry run (including a fill with no price), pause, a refused price (kept as it is for SPY), an unclear error that did reach Webull, and giving up loudly.
- **Rate limits**: two calls and then a wait for the window, a third quick call held back, a "too many requests" answer widening the gap and never counted as a refusal, the backup check taking turns and leaving a look-up free, two fill alerts at once, an alert that arrives before Webull's order record catches up, and a busy moment during a sell (tried again at the same price).
- **Orders**: Webull's response shapes, OCC option symbols and client order IDs.
- **Several and percent take-profits**: reading them (and explaining mistakes), the split with spare contracts to the first targets, partial fills that end up split like the whole buy, percent prices, one target refused while the others are placed, dry run, and one take-profit keeping its old IDs.
- **Cancel and close**: only its own sells cancelled, one contract or all, dry run, a cancel that fails, a close that cancels first and then sells at the best bid, a position that shrinks as the take-profit fills, Webull still holding the contracts for a moment, giving up loudly, a timeout that did reach Webull, two positions (asks which; `close all` closes both), and a close that hasn't filled being cancelled.
- **Keys**: reading them from `config.ini`, keys that would steal normal typing refused, `live` refused, a press that closes the position, a double press closing once, and on Windows, a real key message running its command.
- **Settings and commands**: edits that keep comments, a `config.ini` an editor briefly removes or half-saves, `tp` in all its forms, `live`, `dry`, `pause`, `resume`, `status` and `quit`, and the window still taking commands after an error.
- **The whole program**: `main()` from start to `quit` against a fake Webull.
- **The real SDK**: the sell order, cancel and positions requests built by Webull's own SDK and checked field by field, without sending them (skipped if the SDK isn't installed).

CI runs them on Windows with Python 3.10 and 3.13 on every push to `main` and every pull request.

## Project structure

```text
.
├── autotp.py                 # The whole program, about 1,950 lines: settings, prices, orders, the
│                             # Webull connection and its rate limits, alerts, the engine, commands, keys
├── start.bat                 # Double-click to run; passes options on
├── config.example.ini        # Every setting, with blank keys; copied to config.ini on the first run
├── requirements.txt          # webull-openapi-python-sdk
├── tests/test_autotp.py      # 92 tests, most against a fake Webull
├── GUIDE.md                  # How it all works, day to day
├── tools/console_demo.py     # Runs the program against a made-up account, for the pictures
├── tools/pictures.py         # Makes the pictures in docs/ (with Playwright), from tools/pictures/
├── docs/                     # Pictures for this README and the guide
├── .github/workflows/ci.yml  # Runs the tests on Windows
├── DECISIONS.md              # Why it is built the way it is
└── .gitignore                # Keeps config.ini, token/ and logs/ out of git
```

These stay on your PC. They are git-ignored, so they're never on GitHub, and your iCloud mirror is set to skip `config.ini` and `token/`:

- `config.ini`: your settings and keys. Keep it private and never commit it.
- `token/`: Webull's connection approval. Keep it private.
- `logs/`: what it did, day by day (these do go to the iCloud copy).

## If config.ini or token/ is lost

Both stay on this PC only: they're not on GitHub or in the iCloud copy. Together they can place orders on your Webull account.

- Lost `token/`: run `python autotp.py --check` and approve the code again, as in setup step 5.
- Lost `config.ini` (a new PC, say): run `python autotp.py` once to make a fresh one from `config.example.ini`. Reset your key in Webull (Developer Tool > API Management > API Keys Management), paste the new App Key and App Secret in, set your take-profit again, then run `python autotp.py --check`.
- If the PC is lost or someone else may have these files, reset the key in Webull straight away so the old one can't be used.

## Limitations

- **It only runs while its window is open**, on a PC that's awake.
- **Webull Malaysia only**, through its OpenAPI.
- **Single-leg option buys only.** Stocks and spreads are left alone.
- **No US holiday calendar.** On a market holiday it still checks every second during the usual hours.
- **DAY orders.** A take-profit that hasn't filled by the close expires and isn't placed again.
- **Changes apply forward.** A new take-profit applies to the next fills only.
- **No catching up.** A fill it saw in dry run or while paused, or that happened while it wasn't running, never gets a take-profit later.
- **No stop-losses**, and your take-profit is before fees.
- **Keys work on Windows only**, and only while it runs.

## Decisions

The main design choices and their trade-offs are written up in [DECISIONS.md](DECISIONS.md).

## Credits

Designed and built by **[Lohan Ramachandran](https://lohansinux.com)**.

Webull is a trademark of its owner. This project is not affiliated with or endorsed by Webull.

## License

Copyright 2026 Lohan Ramachandran. All rights reserved. You can read and download the code here, but it isn't licensed for reuse or redistribution.
