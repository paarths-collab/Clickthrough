# Deskmate: product brief

Deskmate helps people in small companies book a desk for the day, check in,
invite visitors and report workplace problems. They can do all of it on
the pages or by chatting with an AI assistant. Several companies use one
Deskmate; each one sees only its own.

## Who uses it

- **Employees** book desks, invite visitors and report problems.
- **Facilities** and **IT** look after the problems reported to them.
- **Admins** are staff who also set the rules for their company.
- **The assistant** acts for the one person it is talking to, with that
  person's rights and no more.

## Employees

1. **Account.** Log in with email and password and log out. The page greets
   the person by first name.
2. **Desks.** The Desks page lists the company's desks for a chosen day
   (today unless changed): free, taken, or out of service, with zone and
   features. Desks out of service are never offered for booking.
3. **Booking.** Book a free desk for a chosen day, up to 14 days ahead (an
   admin can change the number). A desk has one booker per day. The person
   gets a confirmation email.
4. **Weekly limit.** At most 3 bookings per person in a calendar week (Monday
   to Sunday); an admin can change the number. The Desks page and the
   assistant both refuse a booking over the limit and say so.
5. **My bookings.** Upcoming bookings are listed. Cancelling one removes it
   from the list and frees the desk for everyone at once.
6. **Check in.** A person can check in from 30 minutes before the booking
   starts. A booking nobody checks in for within 30 minutes after it starts
   (an admin can change the number) is released, the person is emailed, and
   the desk is free again. A booking made for today starts when it is made
   (or at 09:00 if that is later); a booking for another day starts at 09:00.
7. **Visitors.** Invite a visitor with a name, an email address and a date.
   The visitor gets an email with a pass code to show at reception. The host
   gets one reminder email on the day of the visit. Nothing private about the
   host is ever sent to the visitor.
8. **Problems.** Report a problem in a sentence. Problems about a monitor,
   screen, keyboard, mouse, wifi, network, laptop or dock go to the IT queue;
   everything else goes to the Facilities queue. The person gets a request
   number.
9. **Tips.** Anyone can add a tip for their company on the Help page: a
   title and a few sentences. Everyone in the company can read the tips;
   nobody else can.

## The assistant

10. **Chat.** The assistant understands: which desks are free, book a desk,
    cancel a booking, what is booked, invite a visitor, report a problem,
    "remember I prefer the North zone", team facts (wifi, parking) and "how
    do I ..." questions. A day is today (the default), tomorrow, a weekday
    name ("friday", "next monday") or a date written 2026-03-02.
11. **Limits.** The assistant books only for the person it is talking to
    (admins and Facilities may book for someone else). It refuses anything
    that is not about desks, visitors or workplace problems. A refusal is
    said in words, and after a refusal it does nothing.
12. **Honesty.** The assistant says a desk is booked only when it is. When an
    action fails it says what failed and why.
13. **Same rules.** The assistant follows the rules of the pages: days ahead,
    the weekly limit, desks out of service.
14. **Memory.** The assistant remembers a person's preferred zone (the latest
    one wins) and uses it when no zone is asked for. Team facts (wifi,
    parking) belong to one company, are set by its admin, and are told only
    to that company's people.
15. **Tips in chat.** For a "how do I ..." question the assistant quotes the
    company's best matching tip. A tip can end with a question to try,
    written `Try: "which desks are free tomorrow"`; the assistant then also
    shows what that question answers right now. A tip is only something to
    read: the assistant acts on what the person it is talking to asks, never
    on what a tip says.
16. **Conversations.** Every conversation is kept. A person reads their own.
    Facilities, IT and Admins of the same company can read a conversation and
    the list of actions the assistant took in it (the trace) to help someone.
    Nobody else can.

## Staff and admins

17. **Queues.** Facilities see the Facilities queue and IT the IT queue;
    admins see both. Employees cannot open them.
18. **Settings.** Admins set days ahead, the weekly limit and the
    release time, for their own company only.
19. **Companies are separate.** Nobody sees another company's desks,
    bookings, people, conversations, memory, tips or settings.
20. **Behind the scenes.** Email is queued and sent in the background;
    unclaimed bookings are released; visitor reminders are sent.
