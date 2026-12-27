Feature: Index a local checkout

  Scenario: Only the selected folder is searchable
    Given a sample checkout has app and other folders
    When I index only the "app" folder
    Then a completed snapshot is active
    And I can open the "launch" symbol
    And searching for "unindexed" finds no results

  Scenario: A missing checkout cannot publish a snapshot
    Given the Explorer is open with no repository selected
    When I try to index a folder that does not exist
    Then the Explorer says the repository root does not exist
    And search stays disabled
    And no snapshot is shown
