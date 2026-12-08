// Development journal content: a repository-grounded chronology of Telaryn's product and engineering milestones.

export const devlogEntries = [
  {
    slug: "why-i-built-telaryn",
    title: "Why I Built Telaryn",
    date: "2026-08-16",
    chapter: "Origin · The first working system",
    summary: "Telaryn began with a recurring operational problem: important work almost never arrives already organized.",
    tags: ["Product origin", "Work design", "AI"],
    body: [
      { type: "paragraph", text: "Important work rarely begins as a perfectly written task. It begins as a conversation, an email, a meeting, a vague requirement, or somebody saying that something needs to be figured out." },
      { type: "paragraph", text: "Across operational leadership, intelligence work, and technical projects, the same translation burden kept appearing: people had to turn incomplete context into something concrete enough to execute, review, and explain later." },
      { type: "heading", text: "The first boundary mattered more than the first feature" },
      { type: "paragraph", text: "The repository began on August 16 with a small ticket API. Projects, subtasks, an AI review data model, a provider abstraction, an approval workflow, and the first React interface followed the same day. The speed was useful, but the governing rule was more important than the feature count." },
      { type: "quote", text: "AI proposes. Humans approve. Telaryn records." },
      { type: "paragraph", text: "AI output would remain advisory. A person would decide what became authoritative work. That constraint shaped the application from its first working version and later became part of Telaryn’s public identity." }
    ]
  },
  {
    slug: "making-work-traceable",
    title: "Making Work Traceable, Not Merely Editable",
    date: "2026-08-24",
    chapter: "Execution · Authority and history",
    summary: "A task tracker can change fields. A trustworthy work system must explain what changed, why it changed, and who approved it.",
    tags: ["Activity", "Atomic changes", "Human control"],
    body: [
      { type: "paragraph", text: "The early interface could create and edit work, but ordinary editing was not enough. Status changes, progress, acceptance criteria, and subtasks were all parts of one decision surface. Saving them as unrelated mutations would create a technically correct database and a misleading history." },
      { type: "heading", text: "One reviewed decision, one durable record" },
      { type: "paragraph", text: "By August 24, ticket editing had moved toward atomic drawer-session commits, unified Activity, auditable deferred scope, bulk structure entry, and explicit recovery for stalled AI reviews." },
      { type: "points", items: ["Human-authored changes remain distinguishable from AI proposals.", "Related edits commit together instead of leaving partial state.", "Deferred work keeps its reason and can be restored.", "Activity tells the story of the decision rather than listing database noise."] },
      { type: "paragraph", text: "That work established a pattern repeated throughout Telaryn: the interface may simplify a workflow, but it must not erase authority, provenance, or recovery behavior to do it." }
    ]
  },
  {
    slug: "designing-my-work",
    title: "Designing My Work Around Attention",
    date: "2026-08-27",
    chapter: "Focus · Personal execution",
    summary: "The product stopped treating every open ticket as equally important and began helping one person decide what deserves attention now.",
    tags: ["My Work", "Current Focus", "UX"],
    body: [
      { type: "paragraph", text: "A project browser answers what exists. It does not answer what should receive attention next. Telaryn needed a personal execution surface that could reduce noise without pretending to make the decision for the user." },
      { type: "heading", text: "One focus, visible alternatives" },
      { type: "paragraph", text: "My Work introduced a user-chosen Current Focus, deterministic alternatives, recommended next subtasks, attention signals, and intentionally unavailable work. Choosing focus did not silently change ticket status, assignment, or priority." },
      { type: "paragraph", text: "This was a subtle product decision. Recommendation and authority had to remain separate even in a feature designed to be helpful. Telaryn could make the next useful action easier to see; the person still decided what mattered." }
    ]
  },
  {
    slug: "human-governed-project-review",
    title: "Building Human-Governed Project Review",
    date: "2026-08-28",
    chapter: "Intelligence · Bounded review",
    summary: "Project Review became the clearest test of whether Telaryn could use AI deeply without surrendering control.",
    tags: ["Project Review", "Evidence", "Governance"],
    body: [
      { type: "paragraph", text: "Reviewing a whole project is more consequential than improving a ticket description. It requires a stable evidence set, privacy boundaries, durable execution, explainable findings, and a safe path from proposal to action." },
      { type: "heading", text: "The review became a workflow, not a prompt" },
      { type: "points", items: ["A versioned authorized snapshot defines exactly what the provider may inspect.", "Generation runs as a durable background job rather than depending on the browser staying open.", "Evidence references must resolve to the submitted snapshot.", "Each proposal can be approved, rejected, or deferred before anything changes.", "Approved changes receive an exact final preview and apply atomically after freshness checks."] },
      { type: "paragraph", text: "The first snapshot foundation landed August 28. Presentation, persistent decisions, constrained candidate edits, and atomic application followed across August 28–29. The result was not autonomous project management. It was a bounded review system in which the model could reason broadly and the human retained final authority." }
    ]
  },
  {
    slug: "from-local-to-operable",
    title: "Crossing the Local-Application Boundary",
    date: "2026-09-02",
    chapter: "Platform · From laptop to service",
    summary: "Containerization and PostgreSQL forced Telaryn to become reproducible before it could become publicly reachable.",
    tags: ["Containers", "PostgreSQL", "Operations"],
    body: [
      { type: "paragraph", text: "A local SQLite application can hide assumptions about persistence, startup order, networking, migration ownership, and recovery. Moving beyond the laptop meant making those assumptions explicit." },
      { type: "paragraph", text: "On September 2, Telaryn gained a containerized integration environment, PostgreSQL compatibility, and migration proof. The gateway, backend, database, and one-shot migration path could now be exercised together without touching the native development database." },
      { type: "heading", text: "Deployment became part of the product" },
      { type: "paragraph", text: "This was the start of a longer operational story: same-origin API routing, internal-only backend ingress, managed secrets, bounded diagnostics, immutable builds, backup verification, clean-server recovery, and compatible rollback. Reachability alone would never count as readiness." }
    ]
  },
  {
    slug: "building-capture-work",
    title: "Teaching Capture Work to Respect Ambiguity",
    date: "2026-09-16",
    chapter: "Intake · From context to action",
    summary: "Capture Work turned Telaryn’s original idea into a deliberate workflow: begin with incomplete input, compare it with authorized work, and propose a useful next shape.",
    tags: ["Capture Work", "AI", "Product design"],
    body: [
      { type: "paragraph", text: "Users should not need to know whether an input is a Project, a Ticket, an update, or supporting context before they record it. That classification is part of the work Telaryn is supposed to reduce." },
      { type: "paragraph", text: "The guided intake flow landed September 16 with bounded workspace comparison, structured proposals, and human review before creation. Later refinements made clarification adaptive rather than mandatory and distinguished supported, inferred, and recommended material." },
      { type: "heading", text: "Proposal is not authority" },
      { type: "paragraph", text: "The generated structure never becomes authoritative merely because it sounds plausible. The user proceeds through a normal Project or Ticket draft, reviews the proposed definition of done and next actions, and chooses what to create." },
      { type: "quote", text: "The useful outcome is not a confident answer. It is a better decision surface." }
    ]
  },
  {
    slug: "from-atlas-to-telaryn",
    title: "From Atlas Waypoint to Telaryn",
    date: "2026-09-20",
    chapter: "Identity · Naming the product",
    summary: "The project outgrew its working name just as it began to outgrow the boundaries of a personal task tracker.",
    tags: ["Brand", "Product", "Release identity"],
    body: [
      { type: "paragraph", text: "The project began as Atlas and briefly carried the fuller Atlas Waypoint identity. The name worked while the application was primarily an internal development project." },
      { type: "paragraph", text: "By September, the product included governed AI review, personal focus, privacy controls, workspace isolation, search, reports, feedback, mobile execution, and a serious deployment architecture. It needed an identity that belonged to the product rather than the prototype." },
      { type: "heading", text: "A rename as an engineering forcing function" },
      { type: "paragraph", text: "The Telaryn rebrand landed September 20. It required more than replacing visible text: release identity, domain ownership, public language, icons, deployment configuration, documentation, and legacy assumptions all had to be reconciled." },
      { type: "paragraph", text: "The new line—Every action has a purpose—captured the product more accurately. Telaryn was not simply organizing tasks. It was preserving the relationship between context, decisions, action, and outcome." }
    ]
  },
  {
    slug: "moving-telaryn-to-azure",
    title: "Proving Telaryn in Azure",
    date: "2026-09-21",
    chapter: "Staging · Security and recovery",
    summary: "The first real deployment exposed every place where local confidence had to become operational evidence.",
    tags: ["Azure", "Security", "Recovery"],
    body: [
      { type: "paragraph", text: "The Azure staging foundation introduced Container Apps, PostgreSQL, Key Vault, managed identity, private networking, HTTPS, Entra protection, bounded logging, and scripted deployment gates." },
      { type: "paragraph", text: "The first deployment was not a clean victory lap. Gateway routing, identity-provider arguments, secret handling, migration identity, PowerShell serialization, and recovery tooling all produced concrete failures that had to be understood and corrected." },
      { type: "heading", text: "Evidence over optimism" },
      { type: "paragraph", text: "By September 24–25, the staging path could prove public gateway reachability, internal backend isolation, migration success, backup and clean-server recovery, rollback compatibility, log retention, and ingestion limits. The runbooks record what must be true, not merely what usually works." },
      { type: "paragraph", text: "That operational discipline became one of Telaryn’s defining engineering lessons: a system is not ready because it deployed once. It is ready when its boundaries and recovery path can be demonstrated repeatedly." }
    ]
  },
  {
    slug: "shipping-the-first-release-candidate",
    title: "What RC1 Actually Meant",
    date: "2026-09-25",
    chapter: "Release · Defining ready",
    summary: "RC1 was not a claim that Telaryn was finished. It was a commitment to a coherent identity, verified boundaries, and an operable baseline.",
    tags: ["RC1", "Production", "Quality"],
    body: [
      { type: "paragraph", text: "Telaryn v1.0.0-rc.1 received its canonical release identity on September 25. The version and immutable build commit became visible in the product, and the public baseline gained clear About, Privacy, Terms, ownership, and support information." },
      { type: "heading", text: "Ready had to mean more than feature complete" },
      { type: "points", items: ["Frontend, backend, infrastructure, and container checks run as automated quality gates.", "Public pages and protected application boundaries are tested independently.", "Production uses its own persistence, secrets, logging, identity, email, DNS, backup, recovery, and rollback evidence.", "AI remains optional and bounded; core work management remains usable without it.", "Release identity ties the running interface to one reviewed source commit."] },
      { type: "paragraph", text: "The production foundation followed on September 26, along with invitation delivery and first-run guidance. RC1 marked the point where Telaryn could be discussed as a real, operated product while still being honest about its early-release status." },
      { type: "quote", text: "A release candidate is not the end of development. It is the point where readiness becomes a claim that must be supported with evidence." }
    ]
  },
  {
    "slug": "publishing-source-without-publishing-operations",
    "title": "Publishing the Source Without Publishing the Operations",
    "date": "2026-11-10",
    "chapter": "Disclosure · Source and trust",
    "summary": "Making Telaryn's source available required a deliberate distinction between transparency, software rights, and operational access.",
    "tags": [
      "Source availability",
      "Security",
      "Release governance"
    ],
    "body": [
      {
        "type": "paragraph",
        "text": "A working production service and a publicly reviewable codebase are different achievements. Publishing Telaryn's source meant deciding what could be disclosed without exposing private operational material or weakening the boundaries of the running application."
      },
      {
        "type": "heading",
        "text": "Transparency needed its own release gate"
      },
      {
        "type": "paragraph",
        "text": "The November publication work reviewed retained repository history, third-party dependencies and artwork, licensing, public policies, and deployment documentation. The source boundary and history audits became repeatable checks rather than a one-time inspection."
      },
      {
        "type": "points",
        "items": [
          "Source availability does not imply an open-source license.",
          "Private deployment material stays outside the published source boundary.",
          "Approval to publish source does not authorize a production deployment."
        ]
      },
      {
        "type": "paragraph",
        "text": "The source publication milestone was recorded on November 10. Subsequent work continued in the same reviewed repository, retaining independent operational safeguards."
      }
    ]
  },
  {
    "slug": "when-the-tool-became-its-own-customer",
    "title": "When the Tool Became Its Own Customer",
    "date": "2026-12-05",
    "chapter": "Practice · Dogfooding",
    "summary": "Planning a small puzzle application exposed limitations in Telaryn that ordinary feature development had missed.",
    "tags": [
      "Dogfooding",
      "Project Review",
      "Product feedback"
    ],
    "body": [
      {
        "type": "paragraph",
        "text": "A new project to build a daily Cryptoquote puzzle offered a practical test of Telaryn's original premise: turn a rough idea into actionable work. Instead of inventing another feature for the tracker, the goal was to use it to build something else."
      },
      {
        "type": "paragraph",
        "text": "That exercise exposed an approved Project Review batch that could not be applied, along with awkward mobile action styling. The December 5 correction separated new-ticket proposals from existing-field conflict detection and improved the mobile presentation."
      },
      {
        "type": "heading",
        "text": "A saved proposal is not yet an executable plan"
      },
      {
        "type": "paragraph",
        "text": "The next limitation was more subtle. Generated tickets could have useful titles and descriptions while still lacking the acceptance criteria and subtasks needed to implement them. Applying a batch also exposed stale client-side state. Both were recorded as work to improve before the puzzle project became the primary development focus."
      },
      {
        "type": "paragraph",
        "text": "Using the application for a real project made these problems visible in a way that isolated feature checks had not. The next development priorities came from actual friction rather than an expanding wish list."
      }
    ]
  },
  {
    "slug": "making-production-the-authoritative-workspace",
    "title": "Making Production the Authoritative Workspace",
    "date": "2026-12-06",
    "chapter": "Portability · Trusting the migration",
    "summary": "A complete development backlog moved from the local environment to production through Telaryn's own import workflow, with reconciliation rather than guesswork.",
    "tags": [
      "Project import",
      "PostgreSQL",
      "Data fidelity"
    ],
    "body": [
      {
        "type": "paragraph",
        "text": "The development backlog had lived locally since the earliest version of Atlas. Moving it to production was not simply a matter of copying a database. Telaryn needed a portable, authenticated import workflow that respected workspace isolation, preserved work and historical context, and could be reused by other users."
      },
      {
        "type": "heading",
        "text": "Preview first, commit once"
      },
      {
        "type": "points",
        "items": [
          "Validate supported export versions and bounded file sizes before writing.",
          "Preview conflicts, record counts, and unsupported content before explicit approval.",
          "Assign environment-local references while retaining stable public references and original history provenance.",
          "Commit the supported project data transactionally; reject duplicates and leave existing work intact."
        ]
      },
      {
        "type": "paragraph",
        "text": "The production path exposed two failures that local rehearsals had not: a gateway request-size limit and a PostgreSQL enum missing the deferred subtask state. The fixes added bounded gateway verification and a representative 150-ticket PostgreSQL import test covering rollback, replay, provenance, and round-trip fidelity."
      },
      {
        "type": "heading",
        "text": "Reconcile the result, not just the response"
      },
      {
        "type": "paragraph",
        "text": "The final source export, import summary, and production export were compared. All 106 tickets, 1,283 acceptance criteria, 908 subtasks, and 600 historical records were preserved, alongside the project itself: 2,898 records in total. The normalized supported snapshots matched after accounting for expected local reference changes, export timestamps, and imported-history markers."
      },
      {
        "type": "paragraph",
        "text": "Attachments and saved AI reviews were explicitly outside the supported export format. The successful reconciliation established production as the authoritative workspace for Telaryn's own development while retaining the local environment for engineering and testing."
      }
    ]
  },
  {
    "slug": "keeping-the-interface-honest-after-ai-approval",
    "title": "Keeping the Interface Honest After AI Approval",
    "date": "2026-12-06",
    "chapter": "Execution · Authoritative state",
    "summary": "An approved change is only useful when the application shows what was actually saved, without destroying unrelated work.",
    "tags": [
      "React",
      "State synchronization",
      "Regression testing"
    ],
    "body": [
      {
        "type": "paragraph",
        "text": "The production migration made it possible to manage Telaryn's development in Telaryn itself. The next improvement addressed a basic trust issue: after a successful AI-assisted operation, the interface could continue showing old ticket data."
      },
      {
        "type": "heading",
        "text": "A successful write and a successful read are different events"
      },
      {
        "type": "paragraph",
        "text": "The synchronization change reused the existing authoritative collection refresh rather than adding another independent state mechanism. Project Review, Ticket Review, Progress Review, and project import were connected to that path; project summary invalidation also covered ticket creation."
      },
      {
        "type": "paragraph",
        "text": "The failure boundary mattered as much as the happy path. A rejected apply must not appear saved. An acknowledged write followed by a failed read must not encourage a duplicate apply. The interface gained a refresh-only retry, and an in-flight review regression checked that an unrelated unsaved ticket draft survived the refresh."
      },
      {
        "type": "paragraph",
        "text": "The final reviewed change passed 206 frontend tests across 38 files as well as the other source and security checks. A production smoke test confirmed that three newly approved tickets appeared without a manual browser refresh. Broader production acceptance remained open."
      },
      {
        "type": "heading",
        "text": "The next problems were now visible"
      },
      {
        "type": "paragraph",
        "text": "The same test exposed unreadable structured activity values and sparse generated ticket scope. Imported history also needed more readable presentation without losing its original audit details. Those findings became explicit follow-on work rather than being treated as evidence that every workflow was finished."
      },
      {
        "type": "quote",
        "text": "The interface must communicate what was saved, not merely what was proposed."
      }
    ]
  },
  {
    "slug": "from-managing-work-to-delivering-a-product",
    "title": "From Managing Work to Delivering a Product",
    "date": "2026-12-08",
    "chapter": "Practice · From planning to delivery",
    "summary": "Using Telaryn to deliver an independent application demonstrated the value of its development workflow while exposing new opportunities for refinement.",
    "tags": [
      "Dogfooding",
      "Cryptoquote",
      "Release governance"
    ],
    "body": [
      {
        "type": "paragraph",
        "text": "The Cryptoquote project began as an exercise in using Telaryn for something other than building Telaryn itself. What started as a practical test of Project Review evolved into an independent application with its own source repository, release identity, automated quality gates, and public audience."
      },
      {
        "type": "paragraph",
        "text": "The objective was not simply to produce a working puzzle. It was to carry an idea through structured requirements, implementation, editorial review, acceptance criteria, and controlled release decisions using the same workflow Telaryn was designed to support."
      },
      {
        "type": "heading",
        "text": "Independence without unnecessary infrastructure"
      },
      {
        "type": "paragraph",
        "text": "Cryptoquote was deliberately separated from Telaryn's authenticated application services. Its daily puzzles, player progress, statistics, and preferences operate within the browser without requiring accounts or additional backend persistence."
      },
      {
        "type": "paragraph",
        "text": "The existing production gateway provides public access while building the application from a specific reviewed source commit. This maintains independent release identities without introducing another operational environment or expanding access to protected workspace services."
      },
      {
        "type": "heading",
        "text": "Not everything can be validated by a test"
      },
      {
        "type": "paragraph",
        "text": "Building the quotation catalog introduced a different kind of engineering challenge. Automated validation could identify duplicate records, structural problems, and unsuitable puzzle lengths, but it could not determine whether a quotation was meaningful or appropriate for a general audience."
      },
      {
        "type": "paragraph",
        "text": "The resulting collection of 365 quotations from 34 authors required editorial judgment alongside automated checks. Proposed replacements were reviewed and explicitly approved while preserving the scheduled positions and identities of unaffected puzzles."
      },
      {
        "type": "paragraph",
        "text": "That distinction reinforced a principle already established within Telaryn: automation can reduce the burden of review, but it does not replace the judgment responsible for the outcome."
      },
      {
        "type": "heading",
        "text": "Delivery creates better requirements"
      },
      {
        "type": "paragraph",
        "text": "Once Cryptoquote became publicly accessible, development priorities began to change. Automatic letter advancement, daily countdowns, and social achievement cards emerged from practical use rather than speculative requirements."
      },
      {
        "type": "paragraph",
        "text": "The achievement card implementation introduced browser-generated images for social sharing while preserving the application's independence from external services. Its automated verification passed 59 unit tests and 21 browser tests before the source release was approved."
      },
      {
        "type": "paragraph",
        "text": "Further feedback identified opportunities to simplify sharing controls, improve countdown placement, and strengthen mobile navigation between Telaryn and Cryptoquote."
      },
      {
        "type": "paragraph",
        "text": "These observations became the next refinement priorities rather than justification for an immediate expansion into accounts, competitive rankings, or additional infrastructure."
      },
      {
        "type": "quote",
        "text": "A useful product does not need every possible feature. It needs a reliable path from intent to delivery, followed by the discipline to learn from actual use."
      }
    ]
  },
  {
    "slug": "when-assistance-has-to-earn-its-place",
    "title": "When Assistance Has to Earn Its Place",
    "date": "2026-12-08",
    "chapter": "Practice · Feedback into refinement",
    "summary": "Building a contextual puzzle coach exposed friction in Telaryn itself and demonstrated why useful assistance must respond to what a person has already accomplished.",
    "tags": [
      "Dogfooding",
      "Cryptoquote",
      "Contextual assistance",
      "UX"
    ],
    "body": [
      {
        "type": "paragraph",
        "text": "The next Cryptoquote improvement began with a modest goal: make Easy mode more approachable without turning the puzzle into an exercise in revealing answers. A contextual coach would give the player a reason to try another deduction, not fill in the missing letter."
      },
      {
        "type": "heading",
        "text": "The work management tool was part of the experiment"
      },
      {
        "type": "paragraph",
        "text": "Recording the new feature in Telaryn exposed an unexpected ticket creation failure. Production diagnostics identified a database string-length error, and source review exposed a gap in title validation. The precise offending database field was not established. The correction aligned ticket title validation with the existing database limit and provided visible feedback before submission."
      },
      {
        "type": "paragraph",
        "text": "The same workflow revealed a recurring source of friction: entering structured subtasks required separating each title from its description. Bulk entry was extended to recognize title-description pairs and preview the resulting subtasks before creation. An initial frontend regression exposed an accessible-label change caused by the new character counter; the correction preserved the original label while associating the counter separately."
      },
      {
        "type": "paragraph",
        "text": "After the Telaryn correction was deployed, the next real ticket became its production smoke test. The exported ticket confirmed that all twelve original acceptance criteria and seven subtasks were retained, with descriptions and system-assigned references. A frustrating interruption had produced an improvement that would benefit subsequent work, not just this one ticket."
      },
      {
        "type": "heading",
        "text": "A clue should help the player think"
      },
      {
        "type": "paragraph",
        "text": "Cryptoquote v1.1.0 introduced an Easy-mode coach that uses the current substitutions and quotation structure to identify useful patterns, incomplete words, and incorrect guesses. The implementation is deterministic and browser-local. It does not require a model, another service, or changes to the daily quotation schedule."
      },
      {
        "type": "paragraph",
        "text": "A visible thirty-second cooldown gives each clue time to be considered. Usage is retained with the daily session and reflected in local statistics without imposing a scoring penalty. The release passed 67 unit tests and 23 browser tests before its source was integrated."
      },
      {
        "type": "heading",
        "text": "Relevant is not the same as technically correct"
      },
      {
        "type": "paragraph",
        "text": "Production play immediately revealed a limitation the original tests had missed. The coach highlighted a double-letter pattern in a word whose repeated letter had already been resolved. The observation was accurate, but it did not help the player move forward."
      },
      {
        "type": "paragraph",
        "text": "The v1.1.1 refinement excludes resolved double-letter and apostrophe-ending patterns, prioritizes nearly completed words, and retains delivered clue history across edits and reloads. Regression tests cover the observed problem. The acceptance criteria were extended in the existing ticket rather than creating a separate feature initiative."
      },
      {
        "type": "paragraph",
        "text": "The corrective release follows the same reviewed-commit gateway process as earlier versions. Source integration and deployment remain distinct, and final production acceptance still requires observation of the running application."
      },
      {
        "type": "quote",
        "text": "Assistance earns its place by reducing the work that remains, not by repeating what the person already knows."
      }
    ]
  }
];

export function getDevlogEntry(slug) {
  return devlogEntries.find((entry) => entry.slug === slug);
}
