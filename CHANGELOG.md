# Changelog

## v3.12 (unreleased) - admin panel redesign

### Added
- Stat cards, server health, sidebar counters, global search and user role filter in the admin panel.
- Services: limited/banned filters, bulk actions, detail drawer (bottom sheet on phones); new-users line on the sales chart.
- General settings: panel brand name and maintenance mode (blocks purchases, renewals and gift cards for customers).
- Plans can be priced in USD; the Toman price follows a manual rate or the official Bonbast API (new "USD rate" tab under Packages).
- Fix: gift card purchase in the bot now reports failures in the chat and falls back to plain text if the card message cannot be sent.
- Fix: "today" and "last 30 days" sales figures use the same Iran-time windows as the chart filter.
- Sales chart range filter: today, yesterday, last week, last month, all time (Iran time).
- Panel configs table: attached inbounds show as one chip plus a "+N" popover.
- Configs page: "All panel configs" tab lists every client on every active panel, including ones created outside this system (read-only, no credentials; `GET /api/v1/admin/subscriptions/panel-clients`).
- EN / فارسی language switch (login screen and header), saved in the browser. English uses LTR with the sidebar on the left.
- `app/static/admin_theme.css`: Figma design tokens and restyled sidebar, header, cards, tables, buttons, forms, modals and mobile navigation.
- `app/static/admin_ui.js` and `app/static/admin_i18n_en.json`: Tailwind color mapping and the FA to EN dictionary. All three are inlined into the page by the API.

### Changed
- Bot & proxy, campaigns, payment gateways, servers and packages pages are split into sub-tabs.
- Settings is split into sub-tabs (free test, health, payments, web path, security, bots, bot admins, broadcast); the menu item is now just "Settings".
- Desktop layout starts at 1024px; below that the drawer and bottom navigation are used.
- Mobile bottom navigation: Overview, Users, Servers, Finance, Settings.
- The top bar hardware widget shows only on screens 1700px and wider (the dashboard always shows it).
- Telegram admin menu button labels aligned with the design (callbacks unchanged).

### Fixed
- The panel no longer loads Tailwind, Chart.js, Bootstrap Icons, QRCode.js or fonts from public CDNs; they are served from `/static/vendor`, so the page does not break where CDNs are blocked.
- Inline favicon; RAM/Disk values render left-to-right.
