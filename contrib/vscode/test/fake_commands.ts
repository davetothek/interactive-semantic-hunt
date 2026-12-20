// The commands of a chat that the fake server lists, for the client tests.

/** The commands the `chats` listing gives, as an ish newer than 0.21.0 gives them. */
export const LISTED = [
  { name: "/more", argument: "", description: "the full answer of the last question" },
  { name: "/model", argument: "NAME", description: "answer with model NAME" },
  { name: "/quit", argument: "", description: "end the chat" },
];
