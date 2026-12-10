import { Button } from "@/components/ui/button";
import { SIGN_IN_PATH } from "@/lib/paths";
import { Marquee } from "./marquee";
import { Wordmark } from "./wordmark";

export function SignIn() {
  const authFailed = new URLSearchParams(window.location.search).has("auth_error");
  return (
    <div className="flex min-h-dvh flex-col">
      <main className="relative mx-auto grid w-full max-w-5xl flex-1 items-center gap-10 px-4 py-12 md:grid-cols-[1.2fr_1fr]">
        <section className="space-y-6">
          <p className="label-tag motion-safe:animate-slide">Engineering chief of staff</p>
          <Wordmark className="block motion-safe:animate-drop text-7xl md:text-8xl" />
          <h1 className="motion-safe:animate-slide text-3xl leading-tight [animation-delay:.2s]">
            Your twin takes the meeting.
            <br />
            You keep the decisions.
          </h1>
          <p className="max-w-md motion-safe:animate-slide text-lg font-bold [animation-delay:.3s]">
            Sign in with Google. Your twin joins the meetings on your calendar, listens, and
            remembers what the team decided.
          </p>
          {authFailed ? (
            <p role="alert" className="max-w-md font-bold text-red-text">
              Sign-in didn&apos;t complete. Please try again.
            </p>
          ) : null}
          <Button asChild size="lg" className="motion-safe:animate-pop [animation-delay:.45s]">
            <a href={SIGN_IN_PATH}>Sign in with Google</a>
          </Button>
        </section>
        <aside className="relative hidden md:block" aria-hidden="true">
          <div className="comic-panel halftone relative h-72 rotate-[-2deg] motion-safe:animate-pop bg-red [animation-delay:.35s]" />
          <div className="comic-panel absolute -bottom-6 left-6 w-64 rotate-[2deg] motion-safe:animate-pop p-4 font-bold [animation-delay:.6s]">
            Noted. I'll keep the quote too.
          </div>
          <div className="absolute -top-8 -right-4 grid size-32 motion-safe:animate-wobble place-items-center rounded-full border-[3px] border-ink bg-lime text-center font-display text-sm leading-tight uppercase shadow-comic-sm">
            Now in
            <br />
            your
            <br />
            meeting
          </div>
        </aside>
      </main>
      <Marquee />
    </div>
  );
}
