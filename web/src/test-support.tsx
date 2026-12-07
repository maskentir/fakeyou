import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
} from "@tanstack/react-router";
import { render } from "@testing-library/react";
import type { ReactNode } from "react";
import { vi } from "vitest";

export type Exchange = {
  method: string;
  path: string;
  body: unknown;
  query: Record<string, string>;
};

export function stubApi(answer: (exchange: Exchange) => Response) {
  const exchanges: Exchange[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      const text = await request.text();
      const url = new URL(request.url);
      const exchange = {
        method: request.method,
        path: url.pathname,
        body: text ? JSON.parse(text) : undefined,
        query: Object.fromEntries(url.searchParams),
      };
      exchanges.push(exchange);
      return answer(exchange);
    }),
  );
  return exchanges;
}

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

export function testQueryClient(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

export function renderWithQueries(ui: ReactNode, queryClient = testQueryClient()) {
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

export const MEETINGS_MARKER = "meetings list";

export async function renderInRouter(
  ui: ReactNode,
  { queryClient = testQueryClient(), at = "/" }: { queryClient?: QueryClient; at?: string } = {},
) {
  const root = createRootRoute({ component: Outlet });
  const page = createRoute({ getParentRoute: () => root, path: at, component: () => ui });
  const meetings = createRoute({
    getParentRoute: () => root,
    path: "/meetings",
    component: () => <p>{MEETINGS_MARKER}</p>,
  });
  const router = createRouter({
    routeTree: root.addChildren([page, meetings]),
    history: createMemoryHistory({ initialEntries: [at] }),
  });
  await router.load();
  const view = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { ...view, router };
}
