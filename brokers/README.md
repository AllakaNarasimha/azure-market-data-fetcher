---
title: "Broker Integrations"
description: "Contracts for broker authentication, instrument resolution, market data, and trading messages."
ms.topic: reference
---

## Overview

This package authenticates with Dhan and Fyers, resolves broker-specific instrument identifiers, and exposes broker-neutral market-data managers. It also caches downloaded broker master files and publishes trading messages to Azure Service Bus. See [broker_authenticate.py:BrokerAuth], [broker_data_manager.py:IDataManager], and [trading_servicebus_manager.py:TradingServiceBusManager].

## Interface

- `BrokerAuth` provides Dhan and Fyers clients, sessions, and access tokens. `DhanTOTPAuthenticator` and `FyersTOTPAuthenticator` implement broker login and token access. See [broker_authenticate.py:BrokerAuth] and [broker_authenticate.py:DhanTOTPAuthenticator.get_access_token] and [broker_authenticate.py:FyersTOTPAuthenticator.get_access_token].
- `InstrumentResolver.resolve` and `resolve_option` build broker-ready `Instrument` values. `ExpiryResolver` selects expiries, and `HistoryNormalizer.to_candles` converts broker history responses to candle dictionaries. See [broker_data_manager.py:InstrumentResolver.resolve], [broker_data_manager.py:InstrumentResolver.resolve_option], [broker_data_manager.py:ExpiryResolver.resolve], and [broker_data_manager.py:HistoryNormalizer.to_candles].
- `IDataManager` defines quote, history, and option-chain operations implemented by `DhanDataManager` and `FyersDataManager`; the managers also expose their respective expiry-list methods. `PreferredBrokers.managers` creates managers from `PREFER_BROKERS`. See [broker_data_manager.py:IDataManager], [broker_data_manager.py:DhanDataManager.get_price], [broker_data_manager.py:DhanDataManager.get_historical_data], [broker_data_manager.py:DhanDataManager.get_option_chain], [broker_data_manager.py:DhanDataManager.get_expiry_dates], [broker_data_manager.py:FyersDataManager.get_price], [broker_data_manager.py:FyersDataManager.get_historical_data], [broker_data_manager.py:FyersDataManager.get_option_chain], [broker_data_manager.py:FyersDataManager.get_expiries], and [broker_data_manager.py:PreferredBrokers.managers].
- `TradingTopics` defines the package's topic-name constants, and `TradingServiceBusManager.publish_message` publishes a dictionary payload to a named topic. See [trading_servicebus_manager.py:TradingTopics] and [trading_servicebus_manager.py:TradingServiceBusManager.publish_message].

## Invariants

- Dhan market-data calls require `Instrument.security_id`; `_security_id` raises `ValueError` if it is absent. See [broker_data_manager.py:DhanDataManager._security_id].
- `ExpiryResolver.resolve` gives a supplied monthly selector precedence over the weekly selector; without one, the weekly selector defaults to zero. See [broker_data_manager.py:ExpiryResolver.resolve].
- Login attempts for each authenticator use a shared `_LoginGate` that serializes access, reuses a recently validated token, and suppresses retries during its failure cooldown. See [broker_authenticate.py:_LoginGate] and [broker_authenticate.py:DhanTOTPAuthenticator.get_access_token] and [broker_authenticate.py:FyersTOTPAuthenticator.get_access_token].
- Local Fyers authentication, clients, and sessions use a cross-process `SharedCallRateLimiter` to enforce configured per-second and per-minute call caps. Azure clients and sessions do not use this limiter. See [fyers_rate_limit.py:SharedCallRateLimiter] and [broker_authenticate.py:BrokerAuth].
- Local Fyers token exchange retries once after a request exception or HTTP 429 or 5xx response. Other rejected responses are not retried. See [broker_authenticate.py:FyersTOTPAuthenticator._exchange_code].

## Side Effects

- Authentication loads environment-backed configuration and can persist updates to local `local.settings.json` or Azure Key Vault. Access tokens are cached as local JSON files in local mode or through Azure Blob Storage otherwise. See [broker_authenticate.py:ConfigStore.update_value], [broker_authenticate.py:ConfigStore._update_local_settings], [broker_authenticate.py:ConfigStore._update_key_vault_secret], and [broker_authenticate.py:TokenCache.save].
- `MasterFileCache.get` downloads Dhan and Fyers master CSVs. In local mode it writes each file under a date-stamped directory rooted at `local_data/dhan_master` or `local_data/fyers_master`; in Azure mode it uses `BlobSync` for the broker-data Blob container when available, and otherwise returns a direct download without caching. No Cloudflare R2 or S3 upload path is present in the broker source files reviewed. See [broker_data_manager.py:MasterFileCache.get], [broker_data_manager.py:DhanSecurityMaster.LOCAL_DIR], and [broker_data_manager.py:FyersSymbolMaster.LOCAL_DIR].
- The data managers make broker API calls for quotes, historical data, option chains, and expiry lists. See [broker_data_manager.py:DhanDataManager.get_price], [broker_data_manager.py:DhanDataManager.get_quotes], [broker_data_manager.py:DhanDataManager.get_historical_data], [broker_data_manager.py:DhanDataManager.get_option_chain], [broker_data_manager.py:DhanDataManager.get_expiry_dates], [broker_data_manager.py:FyersDataManager.get_price], [broker_data_manager.py:FyersDataManager.get_quotes], [broker_data_manager.py:FyersDataManager.get_historical_data], [broker_data_manager.py:FyersDataManager.get_option_chain], and [broker_data_manager.py:FyersDataManager.get_expiries].
- `TradingServiceBusManager.publish_message` serializes payloads as JSON and sends them through an Azure Service Bus topic sender. See [trading_servicebus_manager.py:TradingServiceBusManager.publish_message].

## Verification

Run: `pytest`
