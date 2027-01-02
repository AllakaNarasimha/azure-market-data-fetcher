---
title: "Historical Option Data Clients"
description: "Contracts for broker API access, underlying-candle synchronization, and rate limiting."
ms.topic: reference
---

## Overview

This package defines the interfaces accepted by the downloader and wraps Fyers calls with configurable pacing and retry behavior. [interfaces.py:FyersOptionDataApi] [interfaces.py:UnderlyingCandleSource] [rate_limited_client.py:RateLimitedFyersClient] [call_rate_limiter.py:CallRateLimiter]

## Interface

- `FyersOptionDataApi` requires `expiry_dates`, `history_underlying_symbols`, and `fno_historical_data`. [interfaces.py:FyersOptionDataApi]
- `UnderlyingCandleSource.sync` accepts symbols and a year span and returns failed symbols. [interfaces.py:UnderlyingCandleSource.sync]
- `RateLimitedFyersClient` exposes the same three broker operations and delegates them through `_call`. [rate_limited_client.py:RateLimitedFyersClient]
- `CallRateLimiter.acquire` waits for an available call slot. [call_rate_limiter.py:CallRateLimiter.acquire]

## Invariants

- Each configured rate window is either disabled with `None` or has a limit of at least one. [call_rate_limiter.py:CallRateLimiter.__init__]
- The limiter accounts for calls in sliding one-second and one-minute windows, when enabled. [call_rate_limiter.py:CallRateLimiter._seconds_until_free]
- The client waits for the configured interval before a call and retries responses matching `rate_limit_code` up to `rate_limit_retries`, waiting `rate_limit_wait_seconds` between attempts. [rate_limited_client.py:RateLimitedFyersClient._call]
- Expired-contract history requests retry HTTP 502 responses and identified local request timeouts twice, after one and two seconds. Each attempt uses the same rate limiter; persistent errors remain failures. [rate_limited_client.py:RateLimitedFyersClient.fno_historical_data]
- This per-call pacing is separate from, and does not replace, the option-chain timer's own `OPTION_CHAIN_BATCH_SPACING_SECONDS` minimum gap between batch starts. [function_app.py:OPTION_CHAIN_BATCH_SPACING_SECONDS]

## Side Effects

- `CallRateLimiter.acquire` may sleep while waiting for capacity; the client also sleeps before calls and after rate-limit responses. [call_rate_limiter.py:CallRateLimiter.acquire] [rate_limited_client.py:RateLimitedFyersClient._call]
- `RateLimitedFyersClient` invokes the corresponding method on the caller-supplied API object. [rate_limited_client.py:RateLimitedFyersClient.expiry_dates] [rate_limited_client.py:RateLimitedFyersClient.history_underlying_symbols] [rate_limited_client.py:RateLimitedFyersClient.fno_historical_data]

## Verification

- Run: `python -m pytest tests/ -q`
