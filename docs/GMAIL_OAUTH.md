# Connect Gmail to Bill Tracker

Use this guide to connect your own Gmail account to a Bill Tracker instance on Dokploy. Bill Tracker supports one Gmail mailbox per deployment. Each person who wants to track their own bills needs their own deployment, database, and Google OAuth client. Use the Google Account that receives the bills to create and authorize the OAuth client.

This guide uses `https://bills.example.com` as the dashboard URL. Replace it with the HTTPS domain for your own deployment. Follow the [Dokploy deployment guide](DEPLOY_DOKPLOY.md) for the database and container setup.

## 1. Create a Web OAuth client in Personal mode

1. Open [Google Cloud's Personal mode setup](https://console.cloud.google.com/auth/overview/personal) while signed in to the Google Account whose Gmail mailbox you will connect.
2. Create a new Personal mode project and choose **Web application** as the application type. Use a name you can recognize, such as **Bill Tracker**, where Google asks for one.
3. Under **Authorized redirect URIs**, add the full callback URL for your deployment.

   ```text
   https://bills.example.com/auth/google/callback
   ```

4. Accept the terms and click **Continue**. Click **Download JSON** in the client creation dialog and save the file privately. Google shows the full client secret at creation time, so save the JSON before closing the dialog.

Google's Personal mode allows the account that created the project to authorize the client, and its refresh tokens are exempt from the seven-day Testing expiration. [Google Personal mode setup and eligibility](https://support.google.com/cloud/answer/15544987)

## 2. Enable the Gmail API

1. In the Google Cloud Console project picker, select the project that owns your OAuth client.
2. Open **APIs & Services → Library**, search for **Gmail API**, then click **Enable**. If the page shows **Manage**, it is already enabled.

Bill Tracker requests the scope `https://www.googleapis.com/auth/gmail.readonly`. This gives the app read-only access to your mailbox. Bill Tracker uses the labels and senders you configure to choose which bills to import. [Enable the Gmail API](https://developers.google.com/workspace/guides/enable-apis#gmail_api) · [Gmail permissions](https://developers.google.com/workspace/gmail/api/auth/scopes)

## 3. Add the Google client to Dokploy

1. Open your **Bill Tracker Compose service → Environment**. Add or update these values using your own Gmail address and dashboard domain.

   ```dotenv
   BILL_INBOX_MAILBOX=you@gmail.com
   BILL_INBOX_REDIRECT_URI=https://bills.example.com/auth/google/callback
   ```

2. Go to **Advanced → Mounts → Add Volume → File Mount**. Enter `google-client.json` as the **File Path** and paste the complete downloaded Web client JSON into **Content**. Compose supplies the destination inside the container.
3. Check that the redirect URL matches exactly in Google Cloud, in the JSON's `web.redirect_uris` list, and in `BILL_INBOX_REDIRECT_URI`. The URL must end in `/auth/google/callback`. Keep the JSON and its client secret in Dokploy and your private backups. [Google redirect URI requirements](https://developers.google.com/identity/protocols/oauth2/web-server)
4. Add your own `sources.toml` as a second File Mount. Use the exact Gmail labels, senders, and account suffixes for your bills. Configure Gmail filters to label incoming bill emails and apply the labels to any older emails you want imported.
5. Save the settings and deploy or redeploy the Compose service.

## 4. Authorize Gmail and verify the connection

1. Sign in to your dashboard using its dashboard username and password, then open `https://bills.example.com/connect-gmail`.
2. Select **Continue to Google**, choose the Google Account named in `BILL_INBOX_MAILBOX`, and approve read-only access. Bill Tracker should return `{"connection":"connected"}`.
3. Open the running **bill-tracker** container's terminal in Dokploy and run:

   ```sh
   bill-inbox check-gmail
   bill-inbox sync
   ```

   The first command checks whether the app can refresh access, find each configured Gmail label, and read a matching bill. The second imports matching bills.

## Use an existing project in External Testing

If you already have a Google Cloud project configured as **External**, use these steps to test the connection.

1. In **Google Auth Platform → Branding**, set the application name, support email, and contact email.
2. In **Audience**, leave the app in **Testing** and add the Gmail address under **Test users**.
3. In **Data Access → Add or Remove Scopes**, add `https://www.googleapis.com/auth/gmail.readonly` and save.
4. In **Clients → Create client**, choose **Web application**, register the full HTTPS callback as an **Authorized redirect URI**, then create the client and download its JSON. Use that project for steps 2 through 4 above.

External Testing Gmail refresh tokens expire after seven days. Reconnect through `/connect-gmail` when prompted. For ongoing single-account use, create a new Personal mode project. Google fixes the audience mode when you configure a Personal project, and an existing External project cannot be converted to Personal mode. [Google consent settings](https://developers.google.com/workspace/guides/configure-oauth-consent) · [Google client setup](https://developers.google.com/workspace/guides/create-credentials#web) · [Token expiration](https://developers.google.com/identity/protocols/oauth2#expiration) · [Personal mode rules](https://support.google.com/cloud/answer/15544987)

## Common errors

| Error | What to check |
| --- | --- |
| `redirect_uri_mismatch` or `invalid_oauth_client` | Compare the domain, HTTPS scheme, and callback path in Google Cloud, the mounted Web client JSON, and the Dokploy environment. Redeploy after replacing the file or environment setting. |
| `client_user_mismatch` or `mailbox_mismatch` | Use the account that owns the Personal mode client and confirm it matches `BILL_INBOX_MAILBOX`. |
| `admin_policy_enforced` | If you use a work or school Google Account, ask your Google Workspace administrator whether your OAuth client can access Gmail. [Google Workspace app access](https://support.google.com/a/answer/7281227) |
| `gmail_api_disabled` | Enable Gmail API in the project that owns the mounted OAuth client. |
| `configured_labels_missing` | Match the exact labels in Gmail, including the parent path for nested labels. |
| `no_matching_statement` | Check that at least one matching bill has the configured label, sender, and a received date within the import range. |
| `reconnect_required` | Open `/connect-gmail` and authorize the same mailbox again. |
