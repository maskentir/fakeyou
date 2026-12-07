import {
  hashKey,
  MutationCache,
  QueryCache,
  QueryClient,
  QueryClientProvider,
} from "@tanstack/react-query";
import { createRouter } from "@tanstack/react-router";
import { meQueryKey } from "@/api/@tanstack/react-query.gen";
import { client } from "@/api/client.gen";
import { ApiError } from "@/lib/api-error";
import { routeTree } from "./routeTree.gen";

client.interceptors.error.use((body, response) => ApiError.from(body, response));

export function signOutOnExpiry(queryClient: QueryClient) {
  const me = meQueryKey();
  return (error: unknown, queryKey?: readonly unknown[]) => {
    const fromMe = queryKey !== undefined && hashKey(queryKey) === hashKey(me);
    if (error instanceof ApiError && error.signedOut && !fromMe) {
      void queryClient.resetQueries({ queryKey: me });
    }
  };
}

export function createQueryClient(): QueryClient {
  const queryClient: QueryClient = new QueryClient({
    queryCache: new QueryCache({
      onError: (error, query) => expire(error, query.queryKey),
    }),
    mutationCache: new MutationCache({
      onError: (error) => expire(error),
    }),
    defaultOptions: {
      queries: {
        retry: (failures, error) =>
          !(error instanceof ApiError && error.status >= 400 && error.status < 500) && failures < 2,
      },
    },
  });
  const expire = signOutOnExpiry(queryClient);
  return queryClient;
}

export const queryClient = createQueryClient();

export const router = createRouter({
  routeTree,
  context: { queryClient },
  defaultPreload: "intent",
  defaultPreloadStaleTime: 0,
  Wrap: ({ children }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  ),
});

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
