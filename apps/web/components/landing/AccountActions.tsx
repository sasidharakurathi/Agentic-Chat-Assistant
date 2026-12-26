"use client";

import Link from "next/link";

import { buttonVariants } from "@/components/ui/button";
import { useSignupOpen } from "@/lib/use-signup-open";
import { cn } from "@/lib/utils";

/** The landing page's header links: Sign in, and Create an account from
 *  640px where anyone may. */
export function HeaderAccountLinks() {
  const signup = useSignupOpen();
  return (
    <>
      <Link href="/login" className={buttonVariants({ variant: "ghost", size: "sm" })}>
        Sign in
      </Link>
      {signup && (
        <Link
          href="/register"
          className={cn(buttonVariants({ size: "sm" }), "hidden sm:inline-flex")}
        >
          Create an account
        </Link>
      )}
    </>
  );
}

/** A section's two ways in; Sign in leads when sign-up is by invite. */
export function AccountActions({ className }: { className?: string }) {
  const signup = useSignupOpen();
  return (
    <div className={cn("flex flex-wrap gap-3", className)}>
      {signup && (
        <Link href="/register" className={buttonVariants({ size: "lg" })}>
          Create an account
        </Link>
      )}
      <Link
        href="/login"
        className={buttonVariants({ variant: signup ? "outline" : "default", size: "lg" })}
      >
        Sign in
      </Link>
    </div>
  );
}
