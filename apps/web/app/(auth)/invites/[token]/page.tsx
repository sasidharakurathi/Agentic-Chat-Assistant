"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { use, useEffect, useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button, buttonVariants } from "@/components/ui/button";
import { CardContent, CardDescription, CardHeader } from "@/components/ui/card";
import { Loading } from "@/components/ui/loading";
import { ApiError, invites, type InvitePreview } from "@/lib/api";
import { useAuth } from "@/lib/auth";

import { AuthCard } from "../../auth-card";

const LINK =
  "text-foreground rounded-sm font-medium underline decoration-1 underline-offset-[3px] hover:decoration-2";

/** The page an invite link opens (`{APP_BASE_URL}/invites/{token}`).
 *
 *  The API has handed out links to this path since Phase 0, but nothing was
 *  here. It shows what the invite is for *before* sign-in (so the invitee
 *  knows which email to use), sends a signed-out visitor through login or
 *  registration and back again, and on accept switches to the new org. */
export default function InvitePage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = use(params);
  const { ready, user, refresh, setActiveOrg, logout } = useAuth();
  const router = useRouter();
  const [invite, setInvite] = useState<InvitePreview | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [accepting, setAccepting] = useState(false);

  useEffect(() => {
    invites
      .preview(token)
      .then(setInvite)
      .catch((err) =>
        setProblem(
          err instanceof ApiError && err.status === 404
            ? "This invite link isn't valid. Ask for a new one."
            : "Couldn't load this invite. Check your connection, then reload the page.",
        ),
      );
  }, [token]);

  async function accept() {
    setAccepting(true);
    setProblem(null);
    try {
      const joined = await invites.accept(token);
      await refresh();
      setActiveOrg(joined.org_id);
      router.push("/assistants");
    } catch (err) {
      setProblem(
        err instanceof ApiError
          ? err.message
          : "Couldn't accept the invite. Check your connection, then try again.",
      );
      setAccepting(false);
    }
  }

  const here = `/invites/${encodeURIComponent(token)}`;
  const wrongAccount = Boolean(
    user && invite && user.email.toLowerCase() !== invite.email.toLowerCase(),
  );

  return (
    <AuthCard>
      <CardHeader>
        <h1 className="font-condensed text-h1 font-semibold break-words">
          {invite ? `Join ${invite.org_name}` : "Invitation"}
        </h1>
        {invite && (
          <CardDescription>
            You&apos;ve been invited as <strong>{roleWords(invite.role)}</strong>. The invite is for{" "}
            <strong className="break-all">{invite.email}</strong>.
          </CardDescription>
        )}
      </CardHeader>
      <CardContent className="flex flex-col gap-3 text-sm">
        {!invite && !problem && <Loading what="the invitation" />}
        {problem && <Alert role="alert">{problem}</Alert>}

        {invite?.status === "accepted" && (
          <p className="text-muted-foreground">
            {user && user.email.toLowerCase() === invite.email.toLowerCase()
              ? `You've joined ${invite.org_name}.`
              : "This invite has already been used."}{" "}
            {user ? (
              <Link href="/assistants" className={LINK}>
                Go to your assistants
              </Link>
            ) : (
              <Link href="/login" className={LINK}>
                Sign in
              </Link>
            )}
          </p>
        )}
        {invite?.status === "expired" && (
          <p className="text-muted-foreground">
            This invite has expired. Ask whoever sent it for a new one.
          </p>
        )}
        {invite?.status === "revoked" && (
          <p className="text-muted-foreground">
            This invite was withdrawn or replaced by a newer one. Ask an admin of the organization
            for a new link.
          </p>
        )}

        {invite?.status === "pending" && !ready && <Loading what="your account" />}

        {invite?.status === "pending" && ready && !user && (
          <div className="flex flex-col gap-2">
            <p className="text-muted-foreground">
              Sign in, or create an account, as {invite.email} to accept.
            </p>
            <Link href={`/register?next=${encodeURIComponent(here)}`} className={buttonVariants()}>
              Create an account
            </Link>
            <Link
              href={`/login?next=${encodeURIComponent(here)}`}
              className={buttonVariants({ variant: "outline" })}
            >
              I already have an account
            </Link>
          </div>
        )}

        {invite?.status === "pending" && user && wrongAccount && (
          <div className="flex flex-col gap-2">
            <p className="text-muted-foreground">
              You are signed in as {user.email}, but this invite is for {invite.email}.
            </p>
            <Button variant="outline" onClick={() => logout(here)}>
              Sign out
            </Button>
          </div>
        )}

        {invite?.status === "pending" && user && !wrongAccount && (
          <Button disabled={accepting} onClick={() => void accept()}>
            {accepting ? "Joining…" : `Join ${invite.org_name}`}
          </Button>
        )}
      </CardContent>
    </AuthCard>
  );
}

/** "admin" → "an admin": roles in words, never the raw value. */
function roleWords(role: string): string {
  // The roles as the rest of the app names them (lib/roles.ts).
  const words: Record<string, string> = {
    owner: "an Owner",
    admin: "an Admin",
    member: "a Builder",
    employee: "an Employee",
  };
  return words[role] ?? role;
}
