# Issue 717 navigation evidence

Synthetic before/after renders of the Inventory landing page. "Admin" has every Inventory permission; "user" has only the unconditional My property and Property incidents destinations. No agency, person or operational data is shown.

- **Design references:** the Administration landing page (`/administration/`) supplies the `admin-group` / `admin-cards` pattern; the signed-in Home page supplies the `main-wide` dashboard convention.
- **Before:** the previous `inventory/home.html` from commit `89dc3233`.
- **After:** this branch's grouped Inventory landing page.
- **Viewports:** desktop 1440×900; mobile 375×812 (full-page screenshots).
- **Rendering:** the Django templates with synthetic context, Chromium 158 via Playwright. The local browser check found no horizontal page overflow at either width.

| View | Before | After |
| --- | --- | --- |
| Admin desktop | `before-admin-desktop.png` | `after-admin-desktop.png` |
| Admin mobile | `before-admin-mobile.png` | `after-admin-mobile.png` |
| User desktop | `before-user-desktop.png` | `after-user-desktop.png` |
| User mobile | `before-user-mobile.png` | `after-user-mobile.png` |