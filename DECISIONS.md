# Decisions

The main choices behind Webull Auto Take-Profit, and what each one costs.
Each entry is short on purpose: the context, the decision, and the consequence.

## Placing the take-profit

### 1. A separate sell after each fill, through Webull Malaysia's OpenAPI
**Context.** A take-profit set by hand as a bracket has to be added to every order, on the device the order is placed
from, at the moment it is placed. That is slow when trading fast, and easy to forget.
**Decision.** Watch the account through Webull Malaysia's OpenAPI, and after each option buy fills, place a separate
sell limit for the contracts that just filled.
**Consequence.** It works for any single-leg option buy, placed from any device (the phone app, the desktop app or
the web), with no change to how the trade is placed. The costs: the program has to be running, and the take-profit is its own order
rather than part of the buy, so getting out early by hand means cancelling its sell first.

### 2. Webull's trade events, with polling as a backup
**Context.** Webull's trade event stream is the fastest way to hear about a fill, but a stream can drop or miss a
message, and a missed fill means a position with no take-profit.
**Decision.** React to trade events: a BUY with scene `FILLED` or `FINAL_FILLED` leads to a look-up of that order's
detail. Separately, the main loop checks open orders and the last 15 minutes of order history, taking turns, and
looks up any order that has left the open list without showing up in the recent ones (a resting order can fill
after it is too old for the 15-minute window). It takes a step every second during US market hours (9:25am to
4:20pm New York time) and every 30 seconds otherwise (decision 7 explains the turns).
**Consequence.** A fill is seen even if the stream is down. If the stream stops for good, the window says it is
relying on the backup check. Both paths can see the same fill, which decision 5 deals with.

### 3. Partial fills are priced from that batch's average
**Context.** Webull reports one average price for all the contracts of an order filled so far, not a price per batch.
**Decision.** For each new batch, work out the batch's own average from the change in the total:
(new average x contracts filled - old average x contracts already covered) / new contracts. If the result looks wrong
(zero or below, or more than three times the order's average), use the order's average instead.
**Consequence.** Each batch gets its own sell at its own fill plus the take-profit. From the tests: 15 filled at 3.50,
then 40 at an average of 3.52, so the other 25 averaged 3.532 and their sell goes at 3.64 with a $10 take-profit.

### 4. Prices round up to a valid price step
**Context.** Webull refuses a limit price that isn't on a valid step, and the step depends on the underlying and the
price: 1 cent for SPY, QQQ and IWM; 1 cent under $3 and 5 cents from $3 for other stocks and ETFs; 5 and 10 cents for
index options (SPX, SPXW, NDX, NDXP, RUT, RUTW, VIX, VIXW).
**Decision.** Round the target up to the step by default (rounding to the nearest step is a setting). If the target
crosses $3, where the step changes, round again on the new step. Never place a sell at or below the fill. If Webull
refuses the sell, later tries use the 5 or 10-cent step, except for SPY, QQQ and IWM: they move in 1 cent at every
price, so a refusal there can't be about the step, and the sell is tried again at the same price (version 1.2).
**Consequence.** With the default rounding (up), the sell is never less than the take-profit asked for, and
sometimes a little more: a $10 take-profit on NVDA bought at 3.52 becomes a sell at 3.65 ($13 a contract). A refused
NVDA sell comes back higher still, at 3.70. A refused SPY sell keeps its price. The symbol lists are in `config.ini`.

## Never selling twice

### 5. A ledger of covered contracts
**Context.** The same fill can arrive from the trade event and from the backup check, sometimes at the same moment
on two threads. Two sells for one buy would open a short or be refused.
**Decision.** For each buy, a ledger records how many contracts already have a sell (or were skipped, failed, or
seen in dry run). Under a lock,
each sighting claims the newly filled contracts before any order is sent, and only the newly claimed contracts are
sold.
**Consequence.** In the tests, eight trade events and a backup check fired at once for one fill produce one sell.
The flip side: contracts that fill while it is paused or in dry run are claimed too, so they never get a sell later,
even after switching to live.

### 6. Client order IDs made from the buy
**Context.** After a timeout or a server error there is no way to tell from the error whether the sell reached
Webull. Trying again blindly could place it twice.
**Decision.** The sell's client order ID comes from the buy: `ATP`, a hash of the buy's ID, then `Q` and the
quantity filled so far, then `L1` to `L5` for each take-profit when there are several (version 1.3; one take-profit
keeps the IDs it always had), with `R1`, `R2` and `R3` added for retries. After an unclear error (no answer, or a
server error), every later try first looks up the earlier IDs at Webull, and so does a last check before it gives
up (version 1.3: before, a refusal after an unclear error stopped the look-ups). When Webull answers with a refusal, the order
definitely wasn't placed, so it tries again after the same short pause, without the look-up, on the 5 or 10-cent
step (at the same price for SPY, QQQ and IWM). A "too many requests" answer also means nothing was placed, but nothing was wrong with the price either, so
that try is repeated at the same price.
**Consequence.** The same buy and quantity always give the same ID. There are up to four tries, with pauses of 0.4, 1
and 2 seconds (longer if Webull is slow to answer), and then a clear message in the window (and on Discord, if set):
"COULD NOT place the take-profit ... Place it yourself." The ledger is what stops repeat sightings; the IDs cover the
case where a try may or may not have got through.

## Living within Webull's limits

### 7. Staying inside Webull's rate limits (version 1.1)
**Context.** Webull allows 2 calls in any 2 seconds to each order list (open orders, order history) and to order
look-ups. Version 1.0's backup check read both order lists every second, which went over that limit, so Webull
answered "too many requests" and the window filled with warnings.
**Decision.** Every call to those endpoints goes through a limiter that keeps a little under Webull's limit and
leaves more room each time Webull still says "too many requests". The backup check takes turns: open orders on one
step and recent orders on the next, so each is read every 2 seconds in US market hours, and it skips a step rather
than wait. Closed-order look-ups wait 2.5 seconds for the recent orders to show the order first, and always leave
one look-up free. Fill alerts go first: they may use every look-up, try again after 0.3 and 0.7 seconds if Webull is
busy or its order record lags the alert, and up to four are handled side by side.
**Consequence.** The "too many requests" warnings stop, and a live fill doesn't queue behind the backup check. The
cost: the backup check reads each list every 2 seconds instead of every second.

## Staying safe

### 8. Fills from before it starts are left alone
**Context.** There may already be positions with their own exits when it starts or restarts.
**Decision.** At startup it reads the open orders and the last 24 hours of orders, and counts every contract already
filled as covered. Only contracts that fill after startup get a sell, including the rest of an order that was partly
filled before.
**Consequence.** A restart never sells positions being managed by hand. The same goes for fills that happen while it
is stopped: after a restart they get no take-profit.

### 9. Dry run by default, live only when asked for
**Context.** A program that places orders should show what it would do before it does it.
**Decision.** `config.example.ini` starts in dry run, which prints each sell it would place and places nothing. Live
needs `live` typed in the window, `--live` when starting it, or `mode = live` in `config.ini`. The mode is saved in
`config.ini` and shown at the top of the window when it starts.
**Consequence.** The first runs are safe. Once switched to live, it stays live on the next start until `dry` is
typed, it is started with `--dry-run`, or the file is changed back. Fills seen in dry run don't get a sell after the
switch (decision 5).

### 10. No stop-losses, by design
**Context.** The program's one job is the take-profit. Getting out of a losing trade is a different decision, made
by hand.
**Decision.** On its own it only ever places take-profit sells. It cancels or sells anything else only when told to,
with `cancel` or `close`, typed or on a key (decisions 18 to 20, version 1.3). It never places a stop-loss.
**Consequence.** If the price drops, the position stays open with only the take-profit working until `close` is
typed or its key pressed. The README says so at the top, and again under how it behaves.

### 11. A guard for margin accounts
**Context.** In a margin account a buy can close a short position. A take-profit sell placed after that buy would
open a new short.
**Decision.** A margin account is refused at startup unless `allow_margin = true` is set in `config.ini`. Every sell,
in any account, is marked as a closing sell (`SELL_TO_CLOSE`): Webull refuses an option sell without it (found live
on 27 Nov 2026, version 1.2.1).
**Consequence.** Nothing changes for a cash account. A margin account needs a deliberate yes, meaning every option buy
on it opens a long position.

### 12. Bracket orders keep their own exits (version 1.2)
**Context.** A buy placed as a bracket (Webull's `OTO` or `OTOCO` order) already has its own take-profit or stop-loss
attached. A second sell from autotp would compete with those exits for the same contracts.
**Decision.** A buy whose `combo_type` is `OTO` or `OTOCO` is claimed in the ledger and skipped, with a line in the
window saying so.
**Consequence.** Bracket trades are left exactly as they were placed. Every other single-leg option buy still gets its
sell, including one placed as part of an `OCO` pair, which has no exits attached.

## The code

### 13. One file: Python's standard library plus the Webull SDK, with `Decimal` for prices
**Context.** It runs on a Windows PC from a double-click, and it should be easy to read and check.
**Decision.** `autotp.py` holds the whole program in about 1,950 lines. The only dependency is Webull's
`webull-openapi-python-sdk`. Every price is a `Decimal`, never a float.
**Consequence.** Nothing else to install or keep up to date, and no rounding drift in the price maths: 3.50 + 0.10
is exactly 3.60.

### 14. `config.ini` is the one place for settings
**Context.** The take-profit and the mode change while it runs, and should still be there after a restart.
**Decision.** `tp`, `live` and `dry` rewrite their own lines in `config.ini` and keep every comment (a change to
two lines, such as going back from several take-profits to one, is a single write). Most edits made
to the file by hand are picked up while it runs (the `[webull]` settings, `use_events`, `allow_margin`, the keys and
`key_sounds` are read at start), and a broken edit is reported and ignored, keeping the last good settings. If an editor saves the file by
replacing it, or it is read half-saved, the current settings stay until the new file is complete (version 1.2).
**Consequence.** One file holds every setting, and the window says each time it picks up a change.

## Keeping secrets out

### 15. On a personal GitHub account, with secrets kept out
**Context.** `config.ini` and `token/` together can place orders on the account, and the logs show trades.
**Decision.** The repository lives on a personal GitHub account rather than the company's (decided on 26 Nov
2026). It started private and was made public on 27 Nov 2026, as a fresh repository with only the cleaned-up
history. On 30 Nov 2026 it took the name WebullAutoTakeProfit, the program's name without the spaces, like the
other repositories on the account; GitHub sends the old links here. `config.ini`, `token/` and `logs/` are
git-ignored. The console picture and GIF come from
`tools/console_demo.py`, which runs the real program against a made-up account, in dry run, with nothing sent to
Webull; the hero and the diagram are drawn with the same made-up numbers.
**Consequence.** No keys, tokens, logs or account IDs are in the repository, and the console output can be made
again at any time.

### 16. Tests that need no account, run on every push
**Context.** A change to a program that places orders needs a check that never touches a real account.
**Decision.** 92 `unittest` tests, most against a fake Webull, and three where Webull's own SDK builds the real
requests (a sell, a cancel and the positions list) without sending them. One runs only on Windows: it sends the
keys listener the same message a key press does. GitHub Actions runs them on Windows with Python 3.10 and 3.13 on every push to `main`.
**Consequence.** The badge at the top of the README shows whether `main` passes, with no keys stored anywhere.

## Version 1.3: several take-profits, close, cancel and keys

### 17. Several take-profits, with the spare contracts going to the first
**Context.** One target for every contract means choosing between selling early and holding for more. The wish was
several targets, each with a share of the contracts and its own amount in dollars or percent. The details were
decided on 1 Dec 2026: when the contracts don't split evenly, the earlier targets sell more, because securing profit
comes first; every contract gets a target (no runner left without one); and every target is placed as soon as the
buy fills.
**Decision.** `levels` in `config.ini` (or `tp 50% +10, 30% +20, 20% +40`) holds up to five targets. Each target
gets its share rounded down, and the spare contracts go one each to the first targets: 25 contracts at 50/30/20
become 13, 7 and 5. The shares must add up to 100%. A percent target is a percent of the fill (`5%`: 3.50 sells at
3.68). Partial fills are split so the buy as a whole ends up as planned (25 fills of one contract still make 13, 7
and 5); if the targets are changed between two fills of one buy, the later batch is split on its own. One target in
dollars stays in `dollars_per_contract`, so a single take-profit works exactly as before, IDs included.
**Consequence.** A small fill can leave the last targets with nothing (2 contracts at 50/30/20 both go to the first).
Each target is its own sell with its own ID ending `L1` to `L5`, so one refused target is reported on its own and the
others still go in. Each target also sends its own Discord message.

### 18. `close` sells at the best bid, with a floor, instead of at the midpoint
**Context.** The request was a command that closes the position immediately, with a limit at the midpoint or
whatever closes it fastest. A limit at the midpoint often waits unfilled while the price moves away, which is the
opposite of immediate. A market order fills at any price, however thin the market.
**Decision.** `close` cancels its own sells on the position, waits half a second for Webull to free the contracts,
reads the position again, and places a DAY sell limit for all of it at the last price less `close_floor_percent`
(20% by default), rounded down to a valid step. A sell limit under the bid sells at the best bid straight away; the
floor only matters if the price is collapsing. It needs only the positions list, not a paid quote subscription. If
Webull refuses, it tries three more times over two seconds (the usual cause is contracts a cancelled sell hasn't
released yet), re-reading the quantity each time. With more than one option position, `close` on its own lists them
and does nothing; `close 729p` or `close all` says which. It then waits up to 3 seconds and reports the fill.
**Consequence.** A close fills at the best bid, not the midpoint: on a wide spread that is the price of getting out
now. If the price falls more than 20% before it fills, the sell waits at the floor and the window says "not filled
yet". Its ID starts with `ATPX`, so `cancel` can take it down.

### 19. `cancel` and `close` act only on its own sells
**Context.** Webull's cancel endpoint says "Only orders placed via API are supported", so the program can't cancel
an order placed in the app.
**Decision.** It keeps a list of its own working sells (IDs starting `ATP`): each one it places, plus what the
open-orders list shows on each backup check. `cancel` uses that list, so it cancels without waiting for another call
to Webull. A cancel that fails (usually because the sell has just filled) is reported, not retried.
**Consequence.** Sells placed in the app stay. If one of them holds the contracts of a position, `close` is refused
and says to cancel that sell in the app.

### 20. Keys that work from any window, for a macro pad
**Context.** The aim is to have `close` and `cancel` on a small macro keyboard, pressed while Webull is in front.
**Decision.** Windows' `RegisterHotKey`, called through `ctypes`, so nothing extra is installed. F13 runs `close` and
F14 runs `cancel` by default: those keys aren't on a normal keyboard, and most programmable macro pads can send them.
`[hotkeys]` in `config.ini` maps any command to any key or combo, except `live`, which is always typed, and except a
key that would take a letter or a number away from normal typing. A press runs its command once; another press while
it is still working is ignored, so a double press can't close twice. Typed and pressed commands take turns. A short
sound follows each press: the usual one, or the error one when the result needs a look.
**Consequence.** One press closes a trade from anywhere on the PC while the program runs. Keys work on Windows only,
and a key another program has already taken is reported at start and left out.

### 21. The window's lines go through a queue
**Context.** In the classic Windows console, clicking into the window and starting to select text pauses every
program writing to it until the selection ends. With several take-profits, the line after the first sell would hold
up the next sells.
**Decision.** Log lines reach the window through a queue and a thread of their own, so the threads that place and
cancel orders never wait for the window. The log file is written as before.
**Consequence.** Selecting text in the window no longer holds up a sell. Lines still show as soon as the window is
free again.
