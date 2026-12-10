import { redirect } from "next/navigation";
// Archived clients now use the first local demonstration.
export function GET() { redirect("/api/test/formlight"); }
export function POST() { redirect("/api/test/formlight"); }
