import { NextRequest, NextResponse } from "next/server";
import { promises as fs } from "fs";
import path from "path";

const WAITLIST_FILE = path.join(process.cwd(), "data", "waitlist.json");
const MAX_EMAIL_LENGTH = 254;
const MAX_ENTRIES = 5000;
const RATE_LIMIT_WINDOW_MS = 15 * 60 * 1000;
const RATE_LIMIT_MAX_REQUESTS = 10;

const ALLOWED_TYPES = new Set(["newsletter", "enterprise", "updates"]);
const ACCESS_TYPE_RE = /^access:(personal|alerts|partner|api):(google|apple|github|email)$/;
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const ZIP_RE = /^\d{5}$/;

const rateLimitStore = new Map<string, { count: number; resetAt: number }>();

function getClientKey(request: NextRequest): string {
  const forwarded = request.headers.get("x-forwarded-for");
  if (forwarded) {
    const first = forwarded.split(",")[0]?.trim();
    if (first) return first;
  }
  const realIp = request.headers.get("x-real-ip")?.trim();
  return realIp || "unknown";
}

function isRateLimited(clientKey: string): boolean {
  const now = Date.now();
  const entry = rateLimitStore.get(clientKey);
  if (!entry || now >= entry.resetAt) {
    rateLimitStore.set(clientKey, { count: 1, resetAt: now + RATE_LIMIT_WINDOW_MS });
    return false;
  }
  if (entry.count >= RATE_LIMIT_MAX_REQUESTS) {
    return true;
  }
  entry.count += 1;
  return false;
}

export async function POST(request: NextRequest) {
  if (isRateLimited(getClientKey(request))) {
    return NextResponse.json(
      { error: "Too many requests. Please try again later." },
      { status: 429 }
    );
  }

  let body: Record<string, unknown>;
  try {
    const parsed = await request.json();
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return NextResponse.json({ error: "Invalid request payload" }, { status: 400 });
    }
    body = parsed as Record<string, unknown>;
  } catch {
    return NextResponse.json({ error: "Invalid JSON body" }, { status: 400 });
  }

  const rawEmail = typeof body.email === "string" ? body.email.trim().toLowerCase() : "";
  if (!rawEmail || rawEmail.length > MAX_EMAIL_LENGTH || !EMAIL_RE.test(rawEmail)) {
    return NextResponse.json({ error: "Valid email required" }, { status: 400 });
  }

  const rawType = typeof body.type === "string" ? body.type.trim() : "newsletter";
  if (!ALLOWED_TYPES.has(rawType) && !ACCESS_TYPE_RE.test(rawType)) {
    return NextResponse.json({ error: "Invalid waitlist type" }, { status: 400 });
  }

  const rawZip = typeof body.zip === "string" ? body.zip.trim() : "";
  if (rawZip && !ZIP_RE.test(rawZip)) {
    return NextResponse.json({ error: "Invalid 5-digit zip code" }, { status: 400 });
  }

  // Append to local JSON file (replace with Supabase later)
  try {
    await fs.mkdir(path.dirname(WAITLIST_FILE), { recursive: true });
    let entries: { email: string; type: string; zip?: string; timestamp: string }[] = [];
    try {
      const existing = await fs.readFile(WAITLIST_FILE, "utf-8");
      const parsed = JSON.parse(existing);
      if (Array.isArray(parsed)) {
        entries = parsed;
      }
    } catch {
      // File doesn't exist yet
    }

    if (entries.some((e) => e.email === rawEmail)) {
      return NextResponse.json({ message: "Already signed up", status: "existing" });
    }

    if (entries.length >= MAX_ENTRIES) {
      return NextResponse.json(
        { error: "Waitlist storage capacity reached" },
        { status: 503 }
      );
    }

    entries.push({
      email: rawEmail,
      type: rawType,
      ...(rawZip ? { zip: rawZip } : {}),
      timestamp: new Date().toISOString(),
    });

    await fs.writeFile(WAITLIST_FILE, JSON.stringify(entries, null, 2));
    return NextResponse.json({ message: "Signed up successfully", status: "new" });
  } catch {
    return NextResponse.json({ error: "Failed to save" }, { status: 500 });
  }
}
