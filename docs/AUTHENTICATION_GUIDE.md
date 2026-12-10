# Authentication guide

Local scans and organization work offline. Downloads require Chrome and appropriate Trains.com access.

1. Open Settings and choose **Sign in**. Complete login in the visible Chrome window within five minutes.
2. Use **Verify session** before hiding Chrome. A saved file alone does not establish that access still works.
3. If access expires, use **Refresh session**. Disable hidden mode if the site needs interaction. A verified session does not guarantee access to every issue.
4. **Forget session** removes the selected local cookie file. Other browsers and devices stay signed in.

Advanced settings contain the cookie path. Use a private folder. Cookies grant account access. Never include them in support requests. Check exported reports for paths and personal metadata.

Direct HTTP requests require HTTPS and check each redirect. Trains.com cookies retain host, path and expiry restrictions. If a legitimate media host is blocked, verify it independently before adding its exact hostname to the comma-separated `TRAINS_MEDIA_HOSTS` environment variable and restarting. External media requests are anonymous.
