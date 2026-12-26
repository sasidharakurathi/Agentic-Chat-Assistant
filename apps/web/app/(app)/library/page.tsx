"use client";

import { LibraryManager } from "@/components/library/LibraryManager";
import { PageHeader } from "@/components/ui/page-header";

/** The organisation's knowledge library (services/library.py). */
export default function LibraryPage() {
  return (
    <div className="mx-auto flex w-full max-w-4xl flex-col gap-6 p-4 sm:p-6">
      <PageHeader
        title="Library"
        description="Documents kept once for every assistant that uses them. Change one here, and each assistant answers from the change once its next version is approved."
      />
      <LibraryManager />
    </div>
  );
}
