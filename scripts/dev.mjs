import { createServer, request as createRequest } from "node:http";
import { readFile, stat } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";

const frontendRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../frontend");
const port = Number(process.env.PORT || 5173);
const apiPort = Number(process.env.API_PORT || 8000);
const contentTypes = {
  ".css": "text/css; charset=utf-8",
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
};

function proxyApi(request, response) {
  const upstream = createRequest({
    hostname: "127.0.0.1",
    port: apiPort,
    path: request.url,
    method: request.method,
    headers: { ...request.headers, host: `127.0.0.1:${apiPort}` },
  }, (upstreamResponse) => {
    response.writeHead(upstreamResponse.statusCode || 502, upstreamResponse.headers);
    upstreamResponse.pipe(response);
  });
  upstream.on("error", () => {
    response.writeHead(502, { "Content-Type": "application/json; charset=utf-8" });
    response.end(JSON.stringify({ error: `Python API is not running on port ${apiPort}` }));
  });
  request.pipe(upstream);
}

const server = createServer(async (request, response) => {
  if (request.url.startsWith("/api/")) {
    proxyApi(request, response);
    return;
  }
  try {
    const pathname = decodeURIComponent(new URL(request.url, "http://localhost").pathname);
    const relativePath = pathname === "/" ? "index.html" : pathname.slice(1);
    const filePath = path.resolve(frontendRoot, relativePath);
    if (!filePath.startsWith(`${frontendRoot}${path.sep}`)) {
      response.writeHead(403);
      response.end("Forbidden");
      return;
    }
    const details = await stat(filePath);
    if (!details.isFile()) throw new Error("Not a file");
    const content = await readFile(filePath);
    const type = contentTypes[path.extname(filePath)] || "application/octet-stream";
    response.writeHead(200, { "Content-Type": type, "Cache-Control": "no-store" });
    response.end(content);
  } catch {
    response.writeHead(404, { "Content-Type": "text/plain; charset=utf-8" });
    response.end("Not found");
  }
});

const host = process.env.HOST || "127.0.0.1";

server.listen(port, host, () => {
  console.log(`HealthBeauty UI: http://${host}:${port}`);
  console.log(`Proxy API: http://127.0.0.1:${apiPort}`);
});
