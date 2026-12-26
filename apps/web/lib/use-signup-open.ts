"use client";

import { useEffect, useState } from "react";

import { auth } from "@/lib/api";

/** Whether this server lets anyone create an account (open sign-up, or a
 *  new install's first account). On a company's own server people join
 *  from an invite, and "Create an account" would only be refused. Until the
 *  server says, no: on that server nothing then appears and goes again. */
export function useSignupOpen(): boolean {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    let gone = false;
    auth
      .providers()
      .then((p) => !gone && setOpen(p.signup))
      .catch(() => {});
    return () => {
      gone = true;
    };
  }, []);
  return open;
}
