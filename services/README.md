---
title: "Services"
description: "Application services for archiving market-data blobs and delivering notifications through Telegram."
---

## Overview

The service package contains the scheduled market-data backup workflow and its Telegram Bot API connection and delivery helpers.

## Interface

- [market_data_backup_service.py:MarketDataBackupService.run] builds a backup ZIP from the configured market-data container and broker-master container, then delivers it through Telegram or the failed-backup fallback.
- [market_data_backup_service.py:BackupResult] reports the source container, blob and byte counts, Telegram message IDs, and optional fallback blob.
- [market_data_backup_service.py:MarketDataBackupService.delete_source_container] deletes the backed-up source container when called after a successful run; a live backup also deletes the broker-master container.
- [telegram_connection.py:TelegramConnection.from_environment] reads Telegram credentials; [telegram_connection.py:TelegramConnection.send_document_url] and [telegram_connection.py:TelegramConnection.send_message_url] provide the Bot API endpoints.
- [telegram_service.py:TelegramService.send_document] uploads a ZIP and returns its Telegram message ID; [telegram_service.py:TelegramService.send_message] sends text and returns its message ID.

## Invariants

- [market_data_backup_service.py:MarketDataBackupService.run] creates the ZIP before any source-container deletion; deletion is a separate `delete_source_container` call.
- [market_data_backup_service.py:MarketDataBackupService._safe_blob_name] rejects absolute, backslash-containing, empty, dot, and parent-traversal blob path components before placing names into the ZIP.
- [market_data_backup_service.py:MarketDataBackupService._fall_back_to_failed_container] preserves the source data if the Telegram delivery path fails and stores the complete ZIP in `backup-failed` when that Azure upload succeeds.
- [telegram_service.py:TelegramService.send_document] rejects files larger than `MAX_DOCUMENT_BYTES` before sending.
- [telegram_connection.py:TelegramConnection.__repr__] redacts the bot token from its representation.

## Side Effects

- [market_data_backup_service.py:MarketDataBackupService._build_zip] downloads Azure Blob contents in chunks and writes a temporary ZIP; [market_data_backup_service.py:MarketDataBackupService.run] removes its temporary directory when the operation exits.
- [telegram_service.py:TelegramService.send_document] and [telegram_service.py:TelegramService.send_message] make HTTPS requests to the Telegram Bot API and may retry failed requests.
- [market_data_backup_service.py:MarketDataBackupService._save_failed_zip] uploads the ZIP to the Azure `backup-failed` container when Telegram delivery fails.
- [market_data_backup_service.py:MarketDataBackupService.delete_source_container] can delete the market-data and broker-master Azure containers.

## Verification

- Run: `pytest` from the repository root (not run during documentation bootstrapping).
