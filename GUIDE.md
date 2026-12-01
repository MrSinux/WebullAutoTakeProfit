# Webull Auto Take-Profit: the guide

How the program works and how to use it day to day, in plain words. It covers version 1.3. Setup is in the [README](README.md#set-up-once); this guide starts once `python autotp.py --check` works.

**Contents**

1. [What it does, in a minute](#1-what-it-does-in-a-minute)
2. [Your trading day](#2-your-trading-day)
3. [Take-profits: one, a percent, or several](#3-take-profits-one-a-percent-or-several)
4. [What happens when you buy](#4-what-happens-when-you-buy)
5. [Getting out: close and cancel](#5-getting-out-close-and-cancel)
6. [Keys and a macro pad](#6-keys-and-a-macro-pad)
7. [Reading the window](#7-reading-the-window)
8. [Dry run, live and pause](#8-dry-run-live-and-pause)
9. [Settings](#9-settings)
10. [What it never does](#10-what-it-never-does)
11. [When something looks wrong](#11-when-something-looks-wrong)
12. [Updating, files and keeping it safe](#12-updating-files-and-keeping-it-safe)

---

## 1. What it does, in a minute

You buy an option in Webull, the way you always do, on your phone or your PC. Within about a second, Auto TP sees the fill and places a **sell limit for the same contracts at your fill price plus your take-profit**, good for the day. Buy 40 at 3.50 with a take-profit of $10 a contract, and it places SELL 40 at 3.60.

- The take-profit can be **dollars a contract** (`tp 10`), a **percent of your fill** (`tp 5%`), or **several targets** that each take a share of the contracts (`tp 50% +10, 30% +20, 20% +40`).
- When you want out, **`close`** cancels its sells on the position and sells all of it at the best bid. **`cancel`** takes its sells down and leaves the position open.
- Both work from a **key** as well, even while Webull is the window in front: F13 runs `close` and F14 runs `cancel`, so a small macro pad can do either in one press.
- It only works **while its window is open** on your PC, and it never places a stop-loss.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/hero-dark.png">
    <img src="docs/hero.png" width="100%" alt="A fill of 25 SPY 27 Nov 727 PUT at 3.40 gets three take-profit sells: 13 at 3.50, 7 at 3.60 and 5 at 3.80. Pressing F13 closes the position: it cancels the three sells and sells at 3.47.">
  </picture>
</p>

## 2. Your trading day

| When | What you do | What you see |
| --- | --- | --- |
| Before the US open | Double-click `start.bat`. The open is 9:30am New York: 10:30pm in Malaysia from November to March, 9:30pm from March to November. | The top of the window: the version, **Mode** (LIVE or DRY RUN), **Take-profit**, what it watches, and **Keys**. |
| Check the top | Make sure the mode and take-profit are what you want. Change them with `live`, `dry` or `tp ...` if not. | `Live fill alerts connected.` a moment later. |
| While you trade | Buy as you normally do. | A `PLACED: SELL ...` line for each sell it places (one per target), and a Discord message if you set a webhook. |
| To change your targets | Type `tp ...` at any time. | `Take-profit is now ...`. It applies to your next fills; sells already placed stay where they are. |
| To get out of a trade | Press **F13**, or type `close` (`close 729p` if you hold more than one option). | `CLOSED 25 x SPY ... sold @ 3.47.` within a few seconds. |
| To take its sells down but stay in | Press **F14**, or type `cancel`. | `Cancelled 3 sell(s): ...` |
| After the close | Type `quit`, or close the window. | Its sells are DAY orders: any that didn't fill expire at the close, and it doesn't place them again. |

A fill gets a take-profit only if the program is running, in live mode and not paused at the time. Anything bought while it was closed, in dry run or paused needs a sell from you.

<p align="center">
  <img src="docs/console.png" width="100%" alt="A session in the window, live against a made-up account: a fill of 40 SPY 728 PUT gets one sell at 3.60; tp 50% +10, 30% +20, 20% +40 is typed; a fill of 25 gets three sells; close 728p closes the first position; F13 closes the second; then status and quit.">
  <br><sub>A whole session, from <code>python tools/console_demo.py</code>: the real program, live against a made-up account on this PC, so nothing goes to Webull.</sub>
</p>

## 3. Take-profits: one, a percent, or several

### One take-profit in dollars

`tp 10` means $10 a contract. An option contract is 100 shares, so $10 a contract is $0.10 on the price: bought at 3.50, it sells at 3.60. Any amount from $1 to $1,000 a contract works. Typing just the number (`20` or `$20`) works too.

### A percent of your fill

`tp 5%` sells 5% above your fill price. Bought at 3.50, that's 3.675, which is rounded up to 3.68. A percent target suits options at very different prices: 5% of 0.80 is 0.04, and 5% of 6.00 is 0.30.

### Several take-profits

`tp 50% +10, 30% +20, 20% +40` splits each fill into three sells: half the contracts at +$10 a contract, 30% at +$20 and 20% at +$40. The rules:

- **Up to five targets**, separated by commas. Each one is a share of the contracts, then its target in dollars (`+10`) or as a percent (`+5%`). You can mix them: `tp 60% +10, 40% +8%`.
- **The shares must add up to 100%**, so every contract gets a target. If they don't, it says so and nothing changes.
- **Each target gets its share rounded down, and the spare contracts go to the first targets**, so more is sold at the nearest price:

  | Contracts | With 50%, 30%, 20% | With 33%, 33%, 34% |
  | --- | --- | --- |
  | 40 | 20, 12, 8 | 14, 13, 13 |
  | 25 | 13, 7, 5 | 9, 8, 8 |
  | 10 | 5, 3, 2 | 4, 3, 3 |
  | 2 | 2, 0, 0 | 1, 1, 0 |

  A small fill can leave the last targets with nothing, as with 2 contracts above. Targets with no contracts get no sell.
- **All the sells go in at once**, as soon as the buy fills. Each is its own order in Webull, and each gets its own line in the window, marked `(1 of 3)`, `(2 of 3)` and so on.
- `tp 20` (one dollar amount) goes back to a single take-profit.

### Partial fills

Webull often fills a buy in pieces: 10 contracts, then the other 15 a second later. Each piece gets its own sells, priced from that piece's own average, so you get a sell as soon as any contracts fill instead of waiting for the rest. That's why one buy can show more than one sell for the same contract.

With several take-profits, the pieces are split so the buy as a whole ends up split as planned: 25 contracts filling one at a time still end up 13, 7 and 5. If you change the targets between two pieces of the same buy, the later piece is split on its own with the new targets.

### Price steps and rounding

Options trade in fixed steps, and a sell between steps is refused. Auto TP rounds every target **up** to the next valid step, so you always get at least your amount:

| Options on | Under $3 | From $3 |
| --- | --- | --- |
| SPY, QQQ, IWM | 1 cent | 1 cent |
| Other stocks and ETFs | 1 cent | 5 cents |
| SPX, SPXW, NDX, NDXP, RUT, RUTW, VIX, VIXW | 5 cents | 10 cents |

With $10 a contract: SPY bought at 3.50 sells at 3.60, NVDA at 3.52 sells at 3.65, and SPXW at 2.93 sells at 3.10. If Webull still refuses a sell, the next try uses the 5 or 10-cent step, in case that option moves in bigger steps than the table says (SPY, QQQ and IWM keep their price).

### Fees

Your take-profit is before fees. Webull's fees are about $0.80 a contract for a round trip on SPY and QQQ options (about $2 on SPXW), so $10 a contract on SPY nets about $9.20.

### Changing it

Type `tp` alone to see the current take-profit. A new one applies to your **next** fills; sells already placed stay where they are (change those in the Webull app, or `cancel` them). `tp` is saved to `config.ini`, so it's still there after a restart.

## 4. What happens when you buy

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/how-it-works-dark.png">
    <img src="docs/how-it-works.png" width="100%" alt="How autotp works, in three lanes: you buy and it fills; Webull reports the fill as a trade event, with a backup check; autotp reads the order, prices the sell and places it; the sell waits in Webull until the price gets there. Below: partial fills, refused sells, fills seen twice, fills from before it started, and what's new in 1.3: several take-profits, close on F13, cancel on F14 and keys for a macro pad.">
  </picture>
</p>

1. **Webull reports the fill.** Auto TP listens to Webull's trade events and looks the order up straight away. If Webull's record lags behind the alert, it asks again a moment later.
2. **A backup check** reads your open orders and your last 15 minutes of orders, taking turns: one list a second from 9:25am to 4:20pm New York time, and one every 30 seconds otherwise. A missed alert never means a missed fill. Webull allows 2 calls in 2 seconds to each list, and it stays inside that.
3. **It reads the order:** how many contracts filled, at what average price, and how many of them already have a sell. A ledger keeps that count for each buy, so a fill seen twice (by the alert and by the backup check) still gets one sell, and only newly filled contracts get one.
4. **It prices the sells:** your fill price plus your take-profit, split across your targets if you set several, each rounded up to a valid step.
5. **It places them:** sell limits, good for the day, marked as closing sells (`SELL_TO_CLOSE`, which Webull needs for any option sell). Each order's ID is made from the buy, so after a timeout it can look up whether an earlier try got through before sending another, and a sell is never placed twice.
6. **If Webull says no,** it tries again, up to four tries in all, with pauses of 0.4, 1 and 2 seconds. A "too many requests" answer is tried again at the same price. If every try fails, the window says `COULD NOT place the take-profit for ...`, a Discord message goes out if you set one, and that sell is yours to place.
7. **The sell waits in Webull** like any order: it shows in the app, and you can change or cancel it there. When the price reaches it, it fills.

What it leaves alone:

- **Sells, stocks and spreads.** Only single-leg option buys get a take-profit.
- **Bracket orders** (OTO or OTOCO in Webull). They bring their own take-profit or stop-loss, so it skips them and says so in the window.
- **Underlyings not in your `symbols` list**, if you set one.
- **Fills from before it started.** A restart never sells positions you're managing yourself. If an order was partly filled before it started, only the contracts that fill afterwards get a sell.
- **Fills while it's in dry run or paused.** These are skipped, not saved for later.

## 5. Getting out: close and cancel

### close

`close` gets you out of a position now. Step by step:

1. It **cancels its own sells** on that position (the take-profits it placed), so Webull frees the contracts they were holding.
2. It waits half a second, then **reads the position again**, in case a take-profit filled in part or in full meanwhile.
3. It places **one sell limit for all that's left, 20% under the last price**, rounded down to a valid step. A sell limit under the bid sells at the **best bid straight away**, so in a normal market you get the bid, not the limit. The limit only matters if the price is collapsing: then it stops the sale going more than 20% lower, and the sell waits in Webull at the limit instead.
4. If Webull refuses (usually because a cancelled sell hasn't released its contracts yet), it tries again up to three more times over about two seconds, reading the position each time.
5. It waits up to three seconds for the fill and tells you how it went.

What you can see afterwards:

| Line | Meaning |
| --- | --- |
| `CLOSED 25 x SPY 27 Nov 727 PUT: cancelled 3 sell(s), then sold @ 3.47.` | Done. |
| `CLOSING 25 x ...: 10 sold @ 3.47 so far; the rest is working at the best bid, down to 2.72. Check Webull.` | Part filled; the rest is still working. |
| `CLOSING 25 x ...: the sell is in at the best bid, down to 2.72, not filled yet. Check Webull.` | Placed, not filled within three seconds. The price may have fallen past the floor. |
| `COULD NOT close ...: <reason>. Close it in Webull (...)` | Webull refused every try. Close it in the app. |
| `... nothing left to close (its take-profit may have filled).` | The position was gone when it looked again. |

**Why not the midpoint?** A limit at the midpoint between the bid and the ask often waits unfilled while the price moves away, which is the opposite of getting out now. A market order fills at any price, however thin the market. Selling at the best bid with a floor 20% under the last price gets you out at once in a normal market and protects you in a collapse. The 20% is `close_floor_percent` in `config.ini` (1 to 90).

**Which position:**

- `close` on its own closes your option position if you hold just one. If you hold more than one, it lists them with the exact command for each and does nothing, so a key press can never close the wrong one.
- `close 729p`, `close 729 put`, `close 731c`, `close spy 729.5c` or the full option symbol picks one.
- `close all` closes every option position on the account.

`close` sells whatever option position matches, including ones Auto TP didn't place a take-profit for (a position from before it started, say).

### cancel

`cancel` cancels the sells Auto TP placed, straight away: all of them, or one contract's with `cancel 729p`. The position stays open, without a take-profit, and Auto TP won't place one again for those contracts. Reply: `Cancelled 3 sell(s): 13 x SPY 27 Nov 727 PUT @ 3.50, ...`.

If a cancel fails, the sell has usually just filled: the window says `COULD NOT cancel the sell for ... It may have filled already; check Webull.`

### What neither can do

Webull lets a program cancel **only the orders it placed itself**. A sell you placed in the Webull app stays when you type `cancel`. If that sell holds the contracts of a position, `close` is refused for that position: cancel your app sell in the app first, then `close` again (or close it in the app).

In dry run, both commands only say what they would do.

## 6. Keys and a macro pad

While the program runs, two keys work from **any window**, even with Webull in front:

| Key | Runs |
| --- | --- |
| **F13** | `close` |
| **F14** | `cancel` |

F13 and F14 aren't on a normal keyboard, so they can't be pressed by accident.

**Choosing a macro pad.** Any small keyboard whose software can send F13 and F14 works. Most programmable pads can, including QMK and VIA ones; check the software's key list for F13 before you buy. If yours can't send them, it can send a combo like `Ctrl+Alt+Shift+C`, and you put that in `config.ini` instead (below).

**Setting it up:**

1. In the pad's software, set one key to F13 and another to F14.
2. Start Auto TP. The top of the window shows `Keys (from any window): F13 = close, F14 = cancel`.
3. To try it safely, type `dry`, press F14, and watch the window: `F14 pressed: cancel` and a reply. Type `live` again when you're done.

**What a press does:** the window shows `F13 pressed: close`, then the same reply as the typed command. A short sound follows: the usual Windows sound when it's done, and the error sound when the reply needs a look (nothing to close, not filled yet, dry run, or a problem). A second press while the first is still working is ignored, so a double press can't close twice. Typed commands and key presses take turns.

**Changing the keys.** They're in `config.ini`, in a `[hotkeys]` section, one line per command:

```ini
[hotkeys]
close = F13
cancel = F14
close all = F15
tp 20 = F16
```

- Any command works on a key, with its argument (`close all`, `cancel 729p`, `tp 20`, `pause`), **except `live`**, which you always type, so going live is always a choice you make in the window.
- A key can be F1 to F24, Pause or Scroll Lock on its own, or a combo with Ctrl, Alt or Win (`Ctrl+Alt+Shift+C`). A letter or number on its own is refused: it would stop you typing that key in every program.
- Two keys for one command: `close = F13, Ctrl+Alt+Shift+C`. A blank value means no key: `cancel =`.
- Without a `[hotkeys]` section, F13 and F14 are used.
- Restart the program after changing them. `key_sounds = false` under `[advanced]` turns the sounds off.

If a key does nothing: check that the program is running and the top of its window lists the key. If another program already uses that key, the window says `Couldn't use F13 for close: another program is using that key.` at start; pick another key. The keys work on Windows only.

## 7. Reading the window

| Line | Meaning |
| --- | --- |
| `PLACED: SELL 40 x SPY 27 Nov 728 PUT bought @ 3.50 -> sell @ 3.60` | A take-profit is in Webull. With several targets, each line ends `(1 of 3)` and so on. |
| `DRY RUN, would place: SELL ...` | Dry run: what it would have placed. Nothing was sent. |
| `COULD NOT place the take-profit for ... Place it yourself.` | Every try failed. Place that sell in the app. |
| `Webull didn't take the sell for ... (try 1): ...` | One try failed; it's trying again. |
| `Skipped ... (not in your symbols list)` | That underlying isn't in `symbols`. |
| `Skipped ... (a bracket order: it has its own exits)` | An OTO or OTOCO buy, left to its own exits. |
| `Paused: no take-profit for ...` | It was paused when that filled. |
| `F13 pressed: close` | A key press, followed by the command's reply. |
| `Webull didn't answer (...). Trying again in 2s.` | A connection problem; it keeps trying on its own. |
| `Settings changed: take-profit ..., live.` | It picked up an edit to `config.ini`. |

`status` shows where things stand:

```text
Mode: LIVE (places real sell orders)
Take-profit: 50% at +$10, 30% at +$20, 20% at +$40 (spare contracts go to the first), rounded up
Watching: every option you buy
Live fill alerts: on; backup check every 1s (open and recent orders take turns)
Since start: 4 placed, 0 failed, 0 dry-run; 0 of its sells open now
Keys (from any window): F13 = close, F14 = cancel
Last: CLOSED 25 x SPY 27 Nov 727 PUT: cancelled 3 sell(s), then sold @ 3.47.
```

"Live fill alerts: on" means Webull's trade events are connected. "connecting" is normal for a moment at start. If it says "unavailable, using the backup check", fills are still caught, within about a second in US hours.

What it does also goes to `logs\autotp.log`, a new file each day, kept for 30 days.

## 8. Dry run, live and pause

- **Dry run** (`dry`): for each fill, it prints the sell it would place and sends nothing. It's how the program starts the very first time.
- **Live** (`live`): real sell orders. `live` and `dry` apply from your next fill, and they're saved in `config.ini`, so the program starts in the mode you left it in. The top of the window always says which.
- **Pause** (`pause`, then `resume`): stops placing take-profits for a while. Not saved: a restart starts placing again.

Fills during dry run or a pause never get a take-profit later. Place those sells yourself.

## 9. Settings

Everything is in `config.ini`, next to `autotp.py`. Each line has a comment that says what it does. Most changes are picked up while it runs, within a second in US hours; the ones marked "restart" are read only when it starts.

| Setting | What it does |
| --- | --- |
| `[webull]` `app_key`, `app_secret`, `account_id`, `environment` | Your API key, and which account. Private. Restart. |
| `dollars_per_contract` | One take-profit in dollars a contract. `tp 20` sets it. |
| `levels` | A percent take-profit or several targets (blank uses `dollars_per_contract`). `tp 5%` or `tp 50% +10, 50% +20` sets it. |
| `mode` | `live` or `dry-run`. The `live` and `dry` commands set it. |
| `symbols` | Only these underlyings, like `SPY, QQQ`. Blank means every option you buy. |
| `rounding` | `up` (the default, so you always get at least your amount) or `nearest`. |
| `poll_seconds` | How often the backup check takes a step in US hours (1 by default, 0.5 at least). |
| `use_events` | Webull's live fill alerts. Restart. |
| `penny_all_prices`, `coarse_ticks` | The price-step lists from section 3. |
| `discord_webhook` | A Discord message for each sell placed, each problem, and each close or cancel. |
| `allow_margin` | Margin accounts only (restart). |
| `close_floor_percent` | How far under the last price a `close` may sell, 1 to 90 (20 by default). |
| `key_sounds` | The sound after each key press. Restart. |
| `[hotkeys]` | The keys, as in section 6. Restart. |

## 10. What it never does

- **No stop-losses.** If the price drops, the position stays open with only the take-profit working, until you `close` it.
- **No catching up.** Fills from before it started, while it was closed, in dry run or paused never get a take-profit later.
- **It never cancels or changes your own orders.** It can only cancel what it placed.
- **It never sells more than you hold.** Every sell is a closing sell.
- **No re-placing.** Its sells are DAY orders: one that hasn't filled by the close expires and isn't placed again.
- **Only while it runs.** It works only while its window is open, on a PC that's awake.
- **No holiday calendar.** On a US market holiday, it still checks every second during the usual hours.

## 11. When something looks wrong

**My sell came in two (or more) pieces.** Webull filled your buy in pieces, and each piece got its own sell as soon as it filled. That's on purpose: the first contracts don't wait for the rest. Together they cover the whole buy.

**A fill got no take-profit.** Check the window for that time: it may have been in dry run, paused, skipped (`symbols`, or a bracket order), or the program wasn't running. Then place that sell yourself.

**`COULD NOT place the take-profit`.** Every try failed, and the reason is on the line. Place it in the app. If it keeps happening, check that Webull's API works (`python autotp.py --check`).

**`close` says COULD NOT close.** Usually a sell you placed in the app is holding those contracts: cancel it in the app, then `close` again. Otherwise close it in the app.

**`close` says not filled yet.** The sell is in at the best bid, but the price fell past the limit before it filled. Check it in Webull, and lower or cancel it there if you want out at any price. A bigger `close_floor_percent` gives more room.

**A key does nothing.** See the end of [section 6](#6-keys-and-a-macro-pad).

**Webull asks for a code again.** The connection approval lapses after 15 days without use. Run `python autotp.py --check` and enter the code, as in the README's setup step 5.

**"Too many requests".** It handles that on its own: it waits, tries again at the same price, and leaves more room between calls from then on.

**The window stopped scrolling.** In the classic Windows console, clicking into the window starts selecting text, which pauses what's shown until you press Esc or right-click. The sells don't wait for it: the program keeps working, and the lines catch up once the selection ends.

**Where are the logs?** `logs\autotp.log`, next to the program, one file a day for 30 days.

## 12. Updating, files and keeping it safe

**Updating.** Replace the program's files with the new version (or `git pull` if you cloned it), then close the window and start `start.bat` again. A running program keeps the old version until it's restarted. `config.ini`, `token\` and `logs\` stay as they are, and new settings use their defaults until you add them.

**The files:**

| File | What it is |
| --- | --- |
| `autotp.py` | The whole program. |
| `start.bat` | Double-click to run it. |
| `config.ini` | Your settings and your API key. **Private.** |
| `token\` | Webull's approval of this PC. **Private.** |
| `logs\` | What it did, day by day. |
| `config.example.ini` | Every setting with its default, copied to `config.ini` on the first run. |

**Keeping it safe.** `config.ini` and `token\` together can place orders on your account. They're never on GitHub, and your iCloud copy skips them. Don't send them to anyone. If the PC is lost, or someone else may have them, reset the key in Webull (Developer Tool > API Management > API Keys Management) straight away, so the old one stops working.

**What changed in each version:**

| Version | What's new |
| --- | --- |
| 1.3 | Several take-profits and percent take-profits; `close` and `cancel`; keys for a macro pad; the window can't hold up a sell. |
| 1.2.1 | Every sell is marked as a closing sell, which Webull needs for option sells. |
| 1.2 | Bracket orders keep their own exits. |
| 1.1 | Stays inside Webull's rate limits, so no "too many requests" errors. |
| 1.0 | The take-profit for each fill, dry run and live, `tp`, `status`, `pause`. |

The design choices behind all this are in [DECISIONS.md](DECISIONS.md).
