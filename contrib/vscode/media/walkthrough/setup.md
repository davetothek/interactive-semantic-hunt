# Set ish up

`ish setup` takes the recommended choice of each step, and asks nothing:

- **Search**: it checks that the embedding model answers, and pulls it
  into Ollama when it is missing.
- **Answers**: it lets Claude answer when the `claude` command is on the
  path, and says where an answer sends text.
- **Server**: when your team keeps a tree on an ish server, give its URL.
  ish signs you in, and asks for your password.

```sh
ish setup --url https://ish.example.com/mcp
```

Run `ish setup --status` to see how each step stands.
