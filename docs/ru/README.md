# Документация Keystone на русском

Это русская точка входа в документацию. Канонические страницы ниже описывают
одну и ту же систему; английские версии остаются источником истины для имён
API, схем, URI и фрагментов кода. Технические названия в обратных кавычках не
переводятся.

## Keystone Network Protocol

В Alpha клиент проверяет подписанные разрешения выбранного выхода и ретрансляторов при допуске пакета. На Bazzite клиент запускает отдельное приложение в изолированной сети. Системный режим доступен только в специально подготовленных виртуальных машинах. На Android можно выбрать подключение к одному устройству или отдельно разрешить интернет-выход. Перед установкой проверьте подпись APK и сохраните данные прежнего приложения.

- [Установка и запуск на Bazzite GNOME](../network-protocol/bazzite-stage-eight.md) · [Проверка APK и подключение на Android](../network-protocol/phone-stage-eight.ru.md)
- [Журнал восьмого этапа, сборки и длительные испытания](../network-protocol/verification-stage-eight.md) · [Материалы для независимой проверки](../network-protocol/audit-stage-eight.md)
- [Результаты седьмого этапа](../network-protocol/verification-stage-seven.md)
- [KNP и клиенты](../network-protocol/README.md) · [Спецификация](../network-protocol/specification.md)
- [Шестой этап, проверенные сборки и границы испытаний](../network-protocol/verification-stage-six.md) · [Материалы для независимого аудита](../network-protocol/audit-stage-six.md)
- [Сборки Android и Linux и результаты пятого этапа](../network-protocol/verification-stage-five.md) · [Замеры производительности](../network-protocol/performance-stage-five.md)
- [Результаты четвёртого этапа](../network-protocol/verification-stage-four.md) · [Результаты третьего этапа](../network-protocol/verification-stage-three.md)
- [Лицензии](../network-protocol/licensing.md) · [Предложение по открытому управлению](../network-protocol/governance.md)

## Super App

- [Продукт Keystone](product.md) · [English](../product.md)
- [Карты, места и навигация](maps.md) · [English](../maps.md)
- [Почта](mail.md) · [English](../mail.md)
- [Continuity устройств](continuity.md) · [English](../continuity.md)
- [Обмен рядом](nearby-exchange.md) · [English](../nearby-exchange.md)
- [Photos](photos.md) · [English](../photos.md)
- [Web Library](web-library.md) · [English](../web-library.md)
- [Universal Inbox](inbox.md) · [English](../inbox.md)
- [Ленты и подкасты](subscriptions.md) · [English](../subscriptions.md)
- [Files](files.md) · [English](../files.md)
- [Tasks](tasks.md) · [English](../tasks.md)
- [Contacts](contacts.md) · [English](../contacts.md)
- [Documents](documents.md) · [English](../documents.md)
- [Capture](capture.md) · [English](../capture.md)
- [Calendar](calendar.md) · [English](../calendar.md)
- [Vaults](vaults.md) · [English](../vaults.md)
- [Messages](messaging.md) · [English](../messaging.md)
- [Collaboration](collaboration.md) · [English](../collaboration.md)

## Архитектура и сеть

- [Архитектура](architecture.md) · [English](../architecture.md)
- [Сеть Keystone](connectivity.md) · [English](../connectivity.md)
- [Протокол](../protocol.md)
- [KNP и сетевые клиенты](../network-protocol/README.md) · [Проверки третьего этапа](../network-protocol/verification-stage-three.md)
- [Content addressing](../content-addressing.md)
- [Devices](devices.md) и [NativeHost](native-host.md)
- [Desktop shell](desktop-shell.md)
- [Browser](browser-agent-runtime.md), [browser security](browser-security.md)
  и [WebRTC permissions](../webrtc-platform-permissions.md)

## Безопасность и доверие

- [Безопасность](security.md) · [English](../security.md)
- [Threat model](threat-model.md) · [English](../threat-model.md)
- [Security invariants](security-invariants.md), [Security Center](security-center.md)
- [Untrusted content](untrusted-content.md), [Content safety](content-safety.md)
- [Secrets](secrets-architecture.md), [OwnerAuthority](owner-authority.md)
- [Add-ons and plugins](plugins.md) · [English](../plugins.md)

## ИИ, агенты и Skills

- [Персональный ИИ](ai.md) · [English](../ai.md)
- [AI runtime](ai-runtime.md), [AI privacy](ai-privacy.md), [AI tools](ai-tools.md)
- [Agents](agents.md), [Agent sessions](agent-sessions.md), [Context engine](context-engine.md)
- [Memory](memory.md), [Memory consolidation](memory-consolidation.md)
- [Automation](agent-automation.md), [Chronos](chronos-agents.md)
- [Пакеты Skills](skill-packages.md), [Skill security](skill-security.md), [Skills](skills.md)
- [Agent workers](agent-workers.md), [Worker delegation](worker-delegation.md)
- [Shared Spaces](shared-spaces.md), [Collaboration](collaboration.md)

## Разработка и релиз

- [Разработка](development.md) · [English](../development.md)
- [Релиз и доказательства](release.md) · [English](../release.md)
- [Таблица готовности платформ](../PLATFORM_READINESS.md)
- [Testing: distributed harness](testing/distributed-harness.md), [failure model](testing/failure-model.md),
  [protocol compatibility](testing/protocol-compatibility.md), [real network](testing/real-network.md)
- [Android](release/android.md), [Windows](release/windows.md), [macOS](release/macos.md), [iOS](release/ios.md)
- [Локализация](../i18n.md)

Английская документация содержит дополнительные узкие developer references;
их ссылки находятся на соответствующих канонических страницах.
