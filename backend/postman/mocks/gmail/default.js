const http = require("http");
const attachment = require("./synthetic-attachment.json");
const prefix = "/gmail/v1/users/me/";

function json(res, status, data) {
  res.writeHead(status, { "Content-Type": "application/json" });
  return res.end(JSON.stringify(data));
}

http.createServer(async (req, res) => {
  const url = new URL(req.url, "http://localhost");
  const path = url.pathname;
  // @endpoint POST /token
  if (req.method === "POST" && path === "/token") {
    let raw = "";
    for await (const chunk of req) raw += chunk;
    const form = new URLSearchParams(raw);
    if (form.get("grant_type") === "refresh_token" && form.get("refresh_token") === "test-refresh") {
      return json(res, 200, { access_token: "test-access" });
    }
    if (form.get("grant_type") === "authorization_code" && form.get("code_verifier")) {
      return json(res, 200, {
        access_token: "test-access", refresh_token: "test-refresh",
        scope: "https://www.googleapis.com/auth/gmail.readonly",
      });
    }
    return json(res, 400, { error: "invalid_grant" });
  }

  if (req.method !== "GET" || !path.startsWith(prefix)) {
    return json(res, 501, { error: "operation not simulated" });
  }
  if (req.headers.authorization !== "Bearer test-access") {
    return json(res, 401, { error: "invalid_credentials" });
  }
  // @endpoint GET /gmail/v1/users/me/profile
  if (path === prefix + "profile") {
    return json(res, 200, { emailAddress: "owner@example.invalid", historyId: "100" });
  }
  // @endpoint GET /gmail/v1/users/me/labels
  if (path === prefix + "labels") {
    return json(res, 200, { labels: [
      { id: "bank", name: "Bills/My Bank" },
      { id: "power", name: "Bills/Electricity" },
    ] });
  }
  // @endpoint GET /gmail/v1/users/me/history
  if (path === prefix + "history") {
    const start = url.searchParams.get("startHistoryId");
    const label = url.searchParams.get("labelId");
    if (start !== "100") {
      return json(res, 400, { error: "unexpected history cursor" });
    }
    if (label === "bank") {
      if (!url.searchParams.get("pageToken")) {
        return json(res, 200, { historyId: "115", nextPageToken: "history-next" });
      }
      if (url.searchParams.get("pageToken") !== "history-next") {
        return json(res, 400, { error: "unexpected history page token" });
      }
      return json(res, 200, { historyId: "120", history: [
        { labelsAdded: [{ message: { id: "late-copy" }, labelIds: ["bank"] }] },
      ] });
    }
    if (label === "power") {
      return json(res, 200, { historyId: "121" });
    }
    return json(res, 400, { error: "unexpected label" });
  }
  // @endpoint GET /gmail/v1/users/me/messages
  if (path === prefix + "messages") {
    if (url.searchParams.get("q") !== "after:1767205799") {
      return json(res, 400, { error: "unexpected timestamp" });
    }
    if (url.searchParams.get("labelIds") !== "bank") {
      return json(res, 200, { messages: [] });
    }
    return url.searchParams.get("pageToken") === "next"
      ? json(res, 200, { messages: [{ id: "copy" }] })
      : json(res, 200, { messages: [{ id: "first" }], nextPageToken: "next" });
  }
  // @endpoint GET /gmail/v1/users/me/messages/:id
  if (path === prefix + "messages/first" || path === prefix + "messages/copy" ||
      path === prefix + "messages/late-copy") {
    return json(res, 200, {
      internalDate: "1781913600000", labelIds: ["bank"],
      payload: {
        mimeType: "multipart/mixed",
        headers: [{ name: "From", value: "Example <statements@example.invalid>" }],
        parts: [{
          partId: "1", filename: "synthetic.pdf", mimeType: "application/pdf",
          body: { attachmentId: "document", size: attachment.size },
        }],
      },
    });
  }
  // @endpoint GET /gmail/v1/users/me/messages/:id/attachments/document
  if (path === prefix + "messages/first/attachments/document" ||
      path === prefix + "messages/copy/attachments/document" ||
      path === prefix + "messages/late-copy/attachments/document") {
    return json(res, 200, attachment);
  }
  return json(res, 501, { error: "operation not simulated" });
}).listen(process.env.PORT || 4500);
