import { api, ApiError, setAuth, setUnauthorizedHandler } from "@/api/client";

const answer = (body: string, status: number) => vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(body, { status }));

test("a proxy's error page or a dropped connection reads as the server being out of reach", async () => {
  answer("<html>502 Bad Gateway</html>", 502);
  await expect(api.get("/api/runs")).rejects.toMatchObject({ status: 502, message: expect.stringContaining("The server couldn't be reached") });
  answer("<!doctype html><title>Oryn OS</title>", 200); // the web server answering with the app instead of the API
  await expect(api.get("/api/runs")).rejects.toMatchObject({ message: expect.stringContaining("The server couldn't be reached") });
  vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Failed to fetch"));
  await expect(api.get("/api/runs")).rejects.toMatchObject({ status: 0, message: expect.stringContaining("The server couldn't be reached") });
});

test("a server that broke says so, and its own messages still come through", async () => {
  answer("Internal Server Error", 500);
  await expect(api.get("/api/runs")).rejects.toMatchObject({ status: 500, message: expect.stringContaining("Something went wrong on the server") });
  answer(JSON.stringify({ detail: "already approved" }), 409);
  await expect(api.get("/api/runs")).rejects.toEqual(new ApiError(409, "already approved"));
});

test("an expired sign-in still signs out, whatever the body holds", async () => {
  const out = vi.fn();
  setAuth({ token: "t", tenantId: "x" });
  setUnauthorizedHandler(out);
  answer("nope", 401);
  await expect(api.get("/api/runs")).rejects.toBeInstanceOf(ApiError);
  expect(out).toHaveBeenCalled();
  setUnauthorizedHandler(null);
  setAuth({ token: null, tenantId: null });
});
