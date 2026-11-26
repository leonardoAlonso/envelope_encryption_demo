Feature: Dockerized envelope-encrypted private notes
  A learner can create and read private JSON notes, inspect their stored envelopes,
  and compare key rotation and PostgreSQL encryption using synthetic data.
  All setup, execution, demonstrations, linting, and tests run through Docker Compose.

  @s1
  Scenario: Start from fresh volumes
    Given Docker Compose has no existing project volumes
    When the learner starts the project using the documented Compose command
    Then setup completes within the documented startup timeout
    And PostgreSQL 18 has pgcrypto installed and the notes schema initialized
    And two demonstration KMS keys and their aliases exist
    And the API health endpoint becomes ready
    And only the API is published to the host at 127.0.0.1:8000

  @s2
  Scenario: Restart without losing notes or KMS keys
    Given a note was created successfully
    When the learner restarts the Compose project without deleting volumes
    Then the note can still be read with its original payload
    And setup preserves existing notes and demonstration KMS key identities

  @s3
  Scenario: Run the production image with least privilege
    When the learner inspects the running API container
    Then it runs Python 3.14 as a non-root user
    And the runtime image contains no compiler or test and lint dependencies

  @s4
  Scenario: Create a note through the public API
    Given the application dependencies are ready
    When the client posts a title and JSON object payload to /notes
    Then the response status is 201
    And the response contains a UUID, title, original payload, and timestamps
    And a subsequent read of that UUID returns the same note

  @s5
  Scenario: Round trip nested JSON and Unicode
    Given a JSON object containing nested objects, arrays, booleans, nulls, numbers, and Unicode
    When the client creates and reads a note containing that object
    Then the returned payload equals the original JSON object

  @s6
  Scenario: Inspect a stored envelope without exposing private content
    Given a note contains a distinctive synthetic private string
    When the learner inspects its stored fields through the documented PostgreSQL command
    Then the title and UUID are visible
    And the envelope contains ciphertext, a 12-byte nonce, a wrapped data key, a concrete KMS key ARN, a format version, and timestamps
    And no persisted note field contains the private string or plaintext data key

  @s7
  Scenario: Give identical payloads independent envelopes
    When the client creates two notes with identical titles and payloads
    Then the notes have different UUIDs, payload ciphertexts, nonces, and wrapped data keys
    And each note reads back successfully

  @s8
  Scenario Outline: Reject invalid API requests
    When the client submits <request>
    Then the response status is 422
    And no note is created

    Examples:
      | request                                  |
      | a note without a title                   |
      | a note without a payload                 |
      | a note whose payload is not a JSON object |
      | a read with an invalid UUID               |

  @s9
  Scenario: Read a missing note
    When the client reads a valid UUID that has no note
    Then the response status is 404

  @s10
  Scenario Outline: Reject a corrupted envelope without disclosing secrets
    Given a stored note has <corruption>
    When the client reads the note
    Then the response is a generic server error
    And the response and application logs disclose no private payload or plaintext data key

    Examples:
      | corruption                       |
      | modified payload ciphertext      |
      | modified nonce                   |
      | modified wrapped data key        |
      | an unsupported format version    |
      | a mismatched concrete key ARN    |
      | another row's complete envelope  |

  @s11
  Scenario: Bind the wrapped key to its encryption context
    Given a data key was generated for a note UUID and format version
    When the learner attempts to unwrap it with a different UUID or format version
    Then KMS rejects decryption

  @s12
  Scenario: Bind payload ciphertext to associated data
    Given a payload was encrypted for a note UUID and format version
    When decryption uses the correct data key but different associated data
    Then authenticated decryption rejects the payload

  @s13
  Scenario Outline: Report dependency unavailability
    Given <dependency> is unavailable after bounded retries
    When the client attempts <operation>
    Then the response status is 503
    And no partial envelope is persisted
    And the response and application logs disclose no private payload or plaintext data key

    Examples:
      | dependency | operation       |
      | PostgreSQL | creating a note |
      | PostgreSQL | reading a note  |
      | KMS        | creating a note |
      | KMS        | reading a note  |

  @s14
  Scenario: Health checks PostgreSQL readiness independently of KMS
    Given PostgreSQL is ready and KMS is unavailable
    When the client requests /health
    Then the response status is 200

  @s15
  Scenario: Health reports PostgreSQL unavailability
    Given PostgreSQL is unavailable
    When the client requests /health
    Then the response status is 503

  @s16
  Scenario: Check the emulator's required KMS capabilities
    Given the demonstration keys exist
    When the learner runs the documented KMS capability CLI command
    Then it confirms GenerateDataKey, Decrypt, and ReEncrypt with encryption context
    And it exits successfully without printing plaintext keys or private payloads

  @s17
  Scenario: Rewrap existing data keys
    Given several notes use the first demonstration KMS key
    When the learner rewraps them to the second key with a bounded batch size
    Then every selected note uses the second concrete KMS key ARN
    And wrapped data keys change while payload ciphertexts and nonces remain unchanged
    And all selected notes return their original payloads

  @s18
  Scenario: Rerun completed rewrapping
    Given all selected notes were already rewrapped to the destination key
    When the learner reruns the same rewrap command
    Then no selected envelope changes
    And the command reports no remaining migrations

  @s19
  Scenario: Resume interrupted rewrapping
    Given a rewrap operation committed some rows and was interrupted
    When the learner reruns the rewrap command
    Then previously committed rows are skipped
    And remaining selected rows migrate successfully
    And all notes return their original payloads

  @s20
  Scenario: Roll back an individual rewrap on KMS failure
    Given a selected note's KMS rewrap request fails
    When the learner attempts to rewrap that note
    Then that note's complete stored envelope remains unchanged
    And the command reports failure without disclosing secrets

  @s21
  Scenario: Safely run concurrent rotation operations
    Given two rotation operations select an overlapping set of notes
    When both operations execute concurrently
    Then row-level locking prevents a partial or mismatched envelope from being committed
    And every affected note remains readable

  @s22
  Scenario: Replace a note's data key
    Given a readable note exists
    When the learner runs the data-key replacement command for its UUID
    Then the note has a new data key, wrapped key, nonce, and payload ciphertext
    And its UUID, title, creation timestamp, and decrypted payload remain unchanged
    And the complete replacement envelope is committed atomically

  @s23
  Scenario: Roll back failed data-key replacement
    Given KMS fails while generating the replacement data key
    When the learner attempts to replace a note's data key
    Then the note's complete stored envelope remains unchanged
    And the command reports failure without disclosing secrets

  @s24
  Scenario: Select a new active key independently of existing notes
    Given an existing note uses the first key
    And the active KMS alias is configured to use the second key
    When the client creates a new note
    Then the new envelope records the second concrete KMS key ARN
    And the existing envelope still records the first concrete KMS key ARN
    And both notes can be read successfully

  @s25
  Scenario: Compare pgcrypto using temporary synthetic data
    Given pgcrypto is installed
    When the learner runs the documented pgcrypto demonstration
    Then it reports a successful synthetic-content round trip
    And it reports rejection of a wrong passphrase
    And its temporary table disappears when its connection closes
    And existing notes and their envelope format remain unchanged
    And the ephemeral passphrase is not printed or persisted by the application

  @s26
  Scenario: Serve concurrent requests within bounded resources
    Given the API is ready
    When multiple clients concurrently create and read different notes
    Then every successful read returns the correct note payload
    And database connections and simultaneous KMS calls remain within configured limits

  @s27
  Scenario: Release the database pool on application shutdown
    Given the API has served database requests
    When the application shuts down normally
    Then its database pool closes within the configured shutdown timeout

  @s28
  Scenario: Browse the API contract
    Given the API is ready
    When the learner opens /docs
    Then Swagger documents POST /notes, GET /notes/{id}, and GET /health

  @s29
  Scenario: Run all verification in Compose
    Given Docker is available without a host Python installation
    When the learner runs the documented testing-profile command
    Then the test target runs the behavior suite and lint checks
    And the command returns a nonzero status if any check fails
