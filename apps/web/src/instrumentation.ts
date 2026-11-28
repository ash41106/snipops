/** Runs once when the Next server starts (dev, `next start` and the standalone server). */
export async function register() {
  if (process.env.NEXT_RUNTIME === "nodejs") {
    const { hardenServer } = await import("./server/edge-hardening");
    hardenServer();
  }
}
