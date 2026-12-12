# AutoClicker (iOS)

Автокликер со встроенным браузером: ставите точки поверх страницы, задаёте интервал и жмёте «Старт».
Клики работают внутри страницы в приложении (песочница iOS не даёт нажимать в других приложениях).

## Сборка
GitHub Actions собирает неподписанный `AutoClicker.ipa` при каждом пуше в `main`
(Releases и Artifacts). Подпишите его своим сертификатом (Sideloadly, ESign, `zsign` и т.п.).

Локально на macOS: `brew install xcodegen && xcodegen generate`, затем откройте `AutoClicker.xcodeproj`.
