-- M7: the prompting-coach tip and example rewrite, attached to the student's own message
-- row (it's feedback about that specific message) so it survives a page reload and shows
-- up in instructor transcript review alongside the message it refers to.
ALTER TABLE messages ADD COLUMN coaching_tip text;
ALTER TABLE messages ADD COLUMN coaching_example_rewrite text;
