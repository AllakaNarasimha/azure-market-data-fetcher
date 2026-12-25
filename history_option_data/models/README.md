---
title: "Historical Option Data Models"
description: "Download configuration and per-expiry manifest state."
ms.topic: reference
---

## Overview

This package holds the immutable configuration value object and the manifest that tracks completion of contract downloads for one expiry. [config.py:HistoryOptionDataConfig] [manifest.py:ExpiryManifest]

## Interface

- `HistoryOptionDataConfig` stores download options and provides `from_dict` and `to_dict` conversions. [config.py:HistoryOptionDataConfig]
- `ExpiryManifest` exposes `contracts`, `is_done`, `record`, `is_complete`, and `save` for one expiry. [manifest.py:ExpiryManifest]

## Invariants

- Configuration rejects `expiry_batch_size` and `parallel_calls` values below one. [config.py:HistoryOptionDataConfig.__post_init__]
- A manifest only carries forward saved contracts when its requested date range matches; an older `DATA_VERSION` retains only `no_data` entries. [manifest.py:ExpiryManifest.__init__]
- An `ok` manifest entry is considered done only while its candle file exists; `no_data` is considered done unless retrying that status was requested. [manifest.py:ExpiryManifest.is_done]

## Side Effects

- `ExpiryManifest` reads its existing JSON state during initialization and writes the updated manifest when `save` is called. [manifest.py:ExpiryManifest.__init__] [manifest.py:ExpiryManifest.save] [layout.py:read_json] [layout.py:write_json]

## Verification

- Run: `python -m pytest tests/ -q`
