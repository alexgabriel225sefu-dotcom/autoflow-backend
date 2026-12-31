/* eslint-disable @next/next/no-img-element -- pre-sized WebP files, no optimiser needed */
import { Engine } from "./engine";
import { Film } from "./film";

export function BrokerHub() {
  return (
    <section className="ld-wrap ld-hub" id="platforms" aria-labelledby="platforms-title">
      <h2 id="platforms-title" data-reveal>Your broker. Your rules.</h2>
      <p className="ld-lead" data-reveal>Apex4Traders works on the platforms you already use.</p>
      <div className="ld-link">
        <div className="ld-tile" data-reveal>
          <img src="/landing/ctrader.svg" alt="cTrader" width={165} height={40} />
        </div>
        <div className="ld-core" aria-hidden="true">
          <i /><i />
          <div><img src="/landing/mark.webp" alt="" width={174} height={152} /></div>
        </div>
        <div className="ld-tile" data-reveal>
          <img src="/metatrader-5-light.png" alt="MetaTrader 5" width={392} height={112} />
        </div>
      </div>
      <div className="ld-link-notes">
        <p><b>Direct connection.</b> Approve it on cTrader’s own page.</p>
        <p><b>Through ApexBridge.</b> Demo accounts only.</p>
      </div>
      <div className="ld-terminals">
        <figure data-reveal>
          <img src="/landing/ctrader-terminal.webp" alt="A cTrader chart with an order panel, simulated data" width={1600} height={900} loading="lazy" />
          <figcaption><b>cTrader.</b> You authorise it yourself. We never ask for your password.</figcaption>
        </figure>
        <figure data-reveal>
          <img src="/landing/mt5-terminal.webp" alt="MetaTrader 5 with the ApexBridge panel, entry, stop and target, simulated data" width={1596} height={900} loading="lazy" />
          <figcaption><b>MetaTrader 5.</b> ApexBridge shows the rule, order and stop on your chart. Demo only.</figcaption>
        </figure>
      </div>
    </section>
  );
}

const FIELDS = [
  ["Market", "EURUSD, 1h"], ["Entry", "RSI(14) below 30"], ["Filter", "Above 200 EMA"],
  ["Risk", "0.5% per trade"], ["Stop", "25 pips"], ["Target", "2R"],
] as const;

export function Sentence() {
  return (
    <section className="ld-wrap" id="how-it-works" aria-labelledby="how-title">
      <h2 id="how-title" data-reveal>Say it once. <br />Read it back.</h2>
      <p className="ld-say" data-say>
        “<b>Buy EURUSD</b> on the <b>1h chart</b> when <b>RSI is below 30</b> and price is{" "}
        <b>above the 200 EMA</b>. Risk <b>0.5%</b> per trade, stop loss <b>25 pips</b>, take profit <b>1:2</b>.”
      </p>
      <dl className="ld-fields">
        {FIELDS.map(([name, value]) => (
          <div key={name} data-say-field><dt>{name}</dt><dd>{value}</dd></div>
        ))}
      </dl>
      <p className="ld-lead" data-reveal>
        Your sentence becomes a rule you can check and change. Nothing is saved or started until you say so.
      </p>
    </section>
  );
}

export function FilmSection() {
  return (
    <section className="ld-wrap" id="watch" aria-labelledby="watch-title">
      <h2 id="watch-title" data-reveal>The whole platform in 90 seconds.</h2>
      <Film />
    </section>
  );
}

export function Technology() {
  return (
    <section className="ld-wrap" id="technology" aria-labelledby="technology-title">
      <h2 id="technology-title" data-reveal>Follow one decision through the engine.</h2>
      <Engine />
    </section>
  );
}

const LEVELS = [
  ["Signals Only", "Tells you about a setup. Places nothing."],
  ["Approval Required", "Proposes the trade and waits for you."],
  ["Full Automation", "Places the demo trade when your rule fires."],
] as const;

export function Decisions() {
  return (
    <section className="ld-wrap" id="product" aria-labelledby="product-title">
      <h2 id="product-title" data-reveal>Know why it traded. And why it didn’t.</h2>
      <div className="ld-bento" id="features">
        <article className="ld-cell ld-cell-test" data-reveal>
          <div>
            <h3>Test it with the costs included</h3>
            <p>Spread, slippage and commission are counted. If there are too few trades to judge, it tells you.</p>
          </div>
          <img src="/landing/backtest.webp" alt="A backtest drawn on the price chart, with its entries and exits" width={1620} height={604} loading="lazy" />
        </article>
        <article className="ld-cell ld-cell-levels" data-reveal>
          <div>
            <h3>You choose who decides</h3>
            <p>Pick one. It is never picked for you.</p>
          </div>
          <ul>
            {LEVELS.map(([name, body]) => <li key={name}><strong>{name}</strong>{body}</li>)}
          </ul>
        </article>
        <article className="ld-cell ld-cell-journal" data-reveal>
          <div>
            <h3>A reason you can read</h3>
            <p>The journal says what a rule found, or why it is waiting.</p>
          </div>
          <img src="/landing/journal.webp" alt="Journal entries, each with its reason" width={1520} height={991} loading="lazy" />
        </article>
        <article className="ld-cell ld-cell-limits" data-reveal>
          <div>
            <h3>Limits that hold</h3>
            <p>Reach your daily loss limit and new trades stop. Open positions are not closed.</p>
          </div>
          <img src="/landing/limits.webp" alt="The loss limits form" width={1800} height={560} loading="lazy" />
        </article>
      </div>
    </section>
  );
}

export function StopAnyTime() {
  return (
    <section className="ld-wrap ld-stop" aria-labelledby="stop-title">
      <h2 id="stop-title" data-reveal>Stop. <span>Any time.</span></h2>
      <img data-reveal src="/landing/stop.webp" alt="The automation panel with its Pause, Stop and Emergency buttons" width={1240} height={589} loading="lazy" />
    </section>
  );
}
