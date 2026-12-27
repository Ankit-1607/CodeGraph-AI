Feature: Choose how the Explorer looks

  Scenario: The default theme follows the system on a narrow screen
    Given the Explorer is open on a narrow screen with a "dark" system theme
    Then the theme preference is "System"
    And the Explorer uses the "dark" appearance
    When the system changes to "light"
    Then the Explorer uses the "light" appearance

  Scenario Outline: An explicit theme overrides the system and survives a reload
    Given the Explorer is open on a narrow screen with a "<system>" system theme
    When I choose the "<preference>" theme
    And I reload the Explorer
    Then the theme preference is "<preference>"
    And the Explorer uses the "<appearance>" appearance
    When I choose the "System" theme
    Then the Explorer uses the "<system>" appearance

    Examples:
      | system | preference | appearance |
      | dark   | Light      | light      |
      | light  | Dark       | dark       |
