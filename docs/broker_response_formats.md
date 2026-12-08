# Broker Response Formats

This document captures the raw Option Chain response structures received from supported brokers before normalization.

## FYERS Option Chain Response

### Endpoint

`GET https://api-t1.fyers.in/data/options-chain-v3`

Sent as query-string parameters with the header `Authorization: <app_id>:<access_token>`.

### Parameters

| Parameter | Type | Required | Description |
|---|---|---|---|
| `symbol` | string | yes | Underlying symbol, e.g. `NSE:NIFTY50-INDEX` |
| `strikecount` | int | yes | Strikes on each side of ATM; response has 1 underlying row plus strikes (CE and PE) |
| `timestamp` | string | no | Expiry epoch from `expiryData[].expiry`; empty string selects the nearest expiry |
| `greeks` | string | no | `"1"` requests `delta`, `gamma`, `theta`, `vega`, `iv` per strike |

### Example Request

As sent by `FyersDataManager.get_option_chain` in `brokers/broker_data_manager.py` (via `fyers.optionchain(params)`):

```python
params = {
    "symbol": "NSE:NIFTY50-INDEX",
    "strikecount": 1,
    "timestamp": "",
    "greeks": "1",
}
response = fyers.optionchain(params)
```

Equivalent HTTP request:

```text
GET /data/options-chain-v3?symbol=NSE:NIFTY50-INDEX&strikecount=1&timestamp=&greeks=1
Authorization: <app_id>:<access_token>
```

### Example Response

Exact response captured from a live call (`NSE:NIFTY50-INDEX`, `strikecount=1`, `greeks=1`) on 08-12-2026 at 17:11 IST (after market close). Untrimmed.

```json
{
  "code": 200,
  "data": {
    "callOi": 249019680,
    "expiryData": [
      {
        "date": "08-12-2026",
        "expiry": "1796724000",
        "expiry_flag": "W"
      },
      {
        "date": "15-12-2026",
        "expiry": "1797328800",
        "expiry_flag": "W"
      },
      {
        "date": "22-12-2026",
        "expiry": "1797933600",
        "expiry_flag": "W"
      },
      {
        "date": "29-12-2026",
        "expiry": "1798538400",
        "expiry_flag": "M"
      },
      {
        "date": "05-01-2027",
        "expiry": "1799143200",
        "expiry_flag": "W"
      },
      {
        "date": "25-01-2027",
        "expiry": "1800871200",
        "expiry_flag": "M"
      },
      {
        "date": "23-02-2027",
        "expiry": "1803376800",
        "expiry_flag": "M"
      },
      {
        "date": "30-03-2027",
        "expiry": "1806400800",
        "expiry_flag": "M"
      },
      {
        "date": "29-06-2027",
        "expiry": "1814263200",
        "expiry_flag": "M"
      },
      {
        "date": "28-09-2027",
        "expiry": "1822125600",
        "expiry_flag": "M"
      },
      {
        "date": "28-12-2027",
        "expiry": "1829988000",
        "expiry_flag": "M"
      },
      {
        "date": "27-06-2028",
        "expiry": "1845712800",
        "expiry_flag": "M"
      },
      {
        "date": "26-12-2028",
        "expiry": "1861437600",
        "expiry_flag": "M"
      },
      {
        "date": "26-06-2029",
        "expiry": "1877162400",
        "expiry_flag": "M"
      },
      {
        "date": "24-12-2029",
        "expiry": "1892800800",
        "expiry_flag": "M"
      },
      {
        "date": "25-06-2030",
        "expiry": "1908612000",
        "expiry_flag": "M"
      },
      {
        "date": "31-12-2030",
        "expiry": "1924941600",
        "expiry_flag": "M"
      },
      {
        "date": "24-06-2031",
        "expiry": "1940061600",
        "expiry_flag": "M"
      }
    ],
    "indiavixData": {
      "ask": 0,
      "bid": 0,
      "description": "INDIAVIX-INDEX",
      "ex_symbol": "INDIAVIX",
      "exchange": "NSE",
      "fyToken": "101000000026017",
      "ltp": 14.43,
      "ltpch": -0.53,
      "ltpchp": -3.54,
      "option_type": "",
      "strike_price": -1,
      "symbol": "NSE:INDIAVIX-INDEX"
    },
    "optionsChain": [
      {
        "ask": 0,
        "bid": 0,
        "description": "NIFTY50-INDEX",
        "ex_symbol": "NIFTY",
        "exchange": "NSE",
        "fp": 26095,
        "fpch": 104.7,
        "fpchp": 0.4,
        "fyToken": "101000000026000",
        "ltp": 25935.35,
        "ltpch": 14.15,
        "ltpchp": 0.05,
        "option_type": "",
        "strike_price": -1,
        "symbol": "NSE:NIFTY50-INDEX"
      },
      {
        "ask": 0.25,
        "bid": 0.2,
        "fyToken": "101126120842759",
        "ltp": 0.2,
        "ltpch": -98.85,
        "ltpchp": -99.8,
        "oi": 39050115,
        "oich": 35354275,
        "oichp": 956.6,
        "option_type": "PE",
        "prev_oi": 3695840,
        "strike_price": 25900,
        "symbol": "NSE:NIFTY26D0825900PE",
        "volume": 2746159260
      },
      {
        "ask": 31,
        "bid": 30.85,
        "fyToken": "101126120842758",
        "ltp": 31,
        "ltpch": -48.45,
        "ltpchp": -60.98,
        "oi": 8126105,
        "oich": 557705,
        "oichp": 7.37,
        "option_type": "CE",
        "prev_oi": 7568400,
        "strike_price": 25900,
        "symbol": "NSE:NIFTY26D0825900CE",
        "volume": 712141495
      },
      {
        "ask": 19.7,
        "bid": 19.55,
        "fyToken": "101126120842761",
        "ltp": 19.55,
        "ltpch": -109,
        "ltpchp": -84.79,
        "oi": 14833845,
        "oich": 14098565,
        "oichp": 1917.44,
        "option_type": "PE",
        "prev_oi": 735280,
        "strike_price": 25950,
        "symbol": "NSE:NIFTY26D0825950PE",
        "volume": 2161369925
      },
      {
        "ask": 0.45,
        "bid": 0.4,
        "fyToken": "101126120842760",
        "ltp": 0.35,
        "ltpch": -58.15,
        "ltpchp": -99.4,
        "oi": 43566315,
        "oich": 39831805,
        "oichp": 1066.59,
        "option_type": "CE",
        "prev_oi": 3734510,
        "strike_price": 25950,
        "symbol": "NSE:NIFTY26D0825950CE",
        "volume": 1627777645
      },
      {
        "ask": 69.2,
        "bid": 69.15,
        "fyToken": "101126120842763",
        "ltp": 69.15,
        "ltpch": -92.5,
        "ltpchp": -57.22,
        "oi": 6814860,
        "oich": 4242290,
        "oichp": 164.9,
        "option_type": "PE",
        "prev_oi": 2572570,
        "strike_price": 26000,
        "symbol": "NSE:NIFTY26D0826000PE",
        "volume": 2203846710
      },
      {
        "ask": 0.1,
        "bid": 0.05,
        "fyToken": "101126120842762",
        "ltp": 0.05,
        "ltpch": -42.1,
        "ltpchp": -99.88,
        "oi": 29897010,
        "oich": 16541910,
        "oichp": 123.86,
        "option_type": "CE",
        "prev_oi": 13355100,
        "strike_price": 26000,
        "symbol": "NSE:NIFTY26D0826000CE",
        "volume": 2392915135
      }
    ],
    "putOi": 221411320
  },
  "message": "",
  "s": "ok"
}
```

### Important FYERS Fields

All fields below sit under the top-level `data` object.

| Field | Description |
|---|---|
| `optionsChain[0]` | Underlying row (`strike_price = -1`, `option_type = ""`); not a contract |
| `optionsChain[].strike_price` | Option strike |
| `optionsChain[].option_type` | CE / PE |
| `optionsChain[].symbol` | Contract symbol |
| `optionsChain[].ltp` | Last traded price |
| `optionsChain[].bid` | Best bid |
| `optionsChain[].ask` | Best ask |
| `optionsChain[].volume` | Trade volume |
| `optionsChain[].oi` | Open interest |
| `optionsChain[].prev_oi` | Previous open interest |
| `optionsChain[].oich` | Open interest change |
| `optionsChain[].oichp` | Open interest change percent |
| `optionsChain[].greeks.delta` | Delta |
| `optionsChain[].greeks.gamma` | Gamma |
| `optionsChain[].greeks.theta` | Theta |
| `optionsChain[].greeks.vega` | Vega |
| `optionsChain[].greeks.iv` | Implied volatility |
| `callOi` / `putOi` | Total call / put open interest |
| `expiryData[].date` | Display expiry date |
| `expiryData[].expiry` | Epoch expiry |
| `indiavixData` | India VIX quote |

Note: this live response contains no `greeks` object even though `greeks=1` was sent. The FYERS API docs say each strike should carry `greeks` (`delta`, `gamma`, `theta`, `vega`, `iv`) when `greeks=1`; it is likely only returned during market hours. Not yet verified.
## DHAN Option Chain Response

### Endpoint

`POST /v2/optionchain`

### Request

```json
{
  "UnderlyingScrip": 13,
  "UnderlyingSeg": "IDX_I",
  "Expiry": "2026-12-26"
}
```

### Example Response

```json
{
  "status": "success",

  "data": {

    "last_price": 25010.75,

    "oc": {

      "25000.000000": {

        "ce": {

          "security_id": 12345,

          "last_price": 125.50,

          "average_price": 123.80,

          "oi": 145000,

          "previous_oi": 140000,

          "volume": 25000,

          "implied_volatility": 13.2,

          "top_bid_price": 125.40,

          "top_bid_quantity": 500,

          "top_ask_price": 125.60,

          "top_ask_quantity": 450,

          "greeks": {
            "delta": 0.52,
            "gamma": 0.0018,
            "theta": -12.5,
            "vega": 8.4
          }

        },

        "pe": {

          "security_id": 12346,

          "last_price": 140.25,

          "oi": 130000,

          "previous_oi": 127000,

          "volume": 22000,

          "implied_volatility": 14.1,

          "top_bid_price": 140.10,

          "top_ask_price": 140.40,

          "greeks": {
            "delta": -0.48,
            "gamma": 0.0019,
            "theta": -11.2,
            "vega": 8.9
          }

        }
      }
    }
  }
}
```

### Important DHAN Fields

| Field | Description |
|---|---|
| `data.oc` | Option chain container |
| strike key | Strike price |
| `ce` | Call contract |
| `pe` | Put contract |
| `last_price` | Last traded price |
| `top_bid_price` | Best bid |
| `top_ask_price` | Best ask |
| `oi` | Open interest |
| `previous_oi` | Previous OI |
| `volume` | Trade volume |
| `implied_volatility` | IV |
| `greeks.delta` | Delta |
| `greeks.gamma` | Gamma |
| `greeks.theta` | Theta |
| `greeks.vega` | Vega |

## Structural Differences

### FYERS

```text
optionsChain[]
    ├── strike_price
    ├── option_type
    ├── greeks{}
```

### DHAN

```text
oc{}
    └── strike
        ├── ce{}
        └── pe{}
```

## Normalization Notes

### FYERS (verified against the stored parquet)

The FYERS chain is stored as a flat table, one row per contract, built by `_chain_frame` in `storage/market_data_cache.py`. Raw FYERS field names are kept; only the items below are changed or added.

```text
optionsChain[] rows       -> one parquet row each (underlying row included, strike_price = -1)
greeks.delta/gamma/theta/vega/iv -> flat columns delta, gamma, theta, vega, iv
oich                      -> stored as oich (NOT renamed to oi_change)
callOi / putOi (data)     -> call_oi / put_oi, repeated on every row
pcr                       = put_oi / call_oi
```

Columns added by the app:

| Column | Description |
|---|---|
| `underlying` | Underlying symbol, e.g. `NSE:NIFTY50-INDEX` |
| `source` | Broker name, e.g. `fyers` |
| `expiry_timestamp` | Expiry epoch string requested (empty for the nearest expiry) |
| `fetched_at` | Fetch time (UTC) |
| `batch_second` | Scheduler batch second that produced the snapshot |
| `call_oi` / `put_oi` | Chain-level total call / put open interest |
| `pcr` | Put/call open interest ratio |

Stored columns (33), in order: `ask`, `bid`, `description`, `ex_symbol`, `exchange`, `fp`, `fpch`, `fpchp`, `fyToken`, `ltp`, `ltpch`, `ltpchp`, `option_type`, `strike_price`, `symbol`, `oi`, `oich`, `oichp`, `prev_oi`, `volume`, `delta`, `gamma`, `theta`, `vega`, `iv`, `underlying`, `source`, `expiry_timestamp`, `fetched_at`, `batch_second`, `call_oi`, `put_oi`, `pcr`.

Notes:

- The underlying row (`strike_price = -1`) has null `oi`, `oich`, `oichp`, `prev_oi`, `volume` and greeks.
- `expiryData` and `indiavixData` are not stored in the option-chain parquet.
- Sample file checked: `option_chain/underlying=NSE%3ANIFTY50-INDEX/year=2026/month=12/day=08` (17,071 rows; 16,674 with greeks).

### DHAN (not verified against stored data)

No DHAN normalization code or stored sample was found, so the mapping below is the intended design only.

```text
oi_change = oi - previous_oi
iv = implied_volatility
```

All downstream processing must use normalized records and never rely on raw broker payloads.
